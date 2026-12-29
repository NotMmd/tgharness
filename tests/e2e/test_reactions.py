"""Offline custom emoji and account-specific reaction round trips."""
from pathlib import Path

from .base import OfflineCase
from .test_send_media import sample

EID = "9007199254740993"
ACC = ("--agent", "--account", "work")


class ReactionTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "90", "--per-chat", "8")
        (self.home / "emoji.webp").write_bytes(sample("webp"))

    def test_read_and_view(self):
        first = self.invoke("--direct", *ACC, "reactions", "@example", "62")["data"]
        self.start_server()
        second = self.invoke(*ACC, "reactions", "https://t.me/example/7/62")
        self.assertEqual(second["meta"]["transport"], "ipc")
        self.assertEqual(first, second["data"])
        self.assertEqual(first["mine"], ["👌"])
        self.assertEqual(first["counts"]["custom:" + EID], 5)
        self.assertEqual(first["custom_emoji"][0], dict(id=EID, source="caption", offset=3, length=2, fallback="👋"))
        self.assertFalse((self.home / "streams").exists())
        args = ("--account", "work", "emoji", "m1:202:-1001234567890:62:7", "--id", EID)
        data = self.invoke(*args)["data"]
        self.assertEqual(Path(data["path"]).read_bytes(), sample("webp"))
        self.assertEqual(data["mime_type"], "image/webp")
        self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "FILE_EXISTS")
        original = self.invoke(*args, "--original")["data"]
        self.assertTrue(original["name"].endswith(".tgs"))
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["thumb", "original"])

    def test_restricted(self):
        self.start_server()
        for mid, eid, code in [(62, "123", "EMOJI_NOT_FOUND"), (54, EID, "PROTECTED_MEDIA"),
                               (62, "0", "INVALID_ARGUMENT"), (62, str(2**63), "INVALID_ARGUMENT")]:
            out = self.invoke("--account", "work", "emoji", "@example", str(mid), "--id", eid, code=1)
            self.assertEqual(out["error"]["code"], code)
        self.assertFalse((self.home / "streams").exists())
        self.assertFalse((self.home / "emoji-lookups").exists())

    def test_guarded_reaction_catches_invisible_callback_swap(self):
        self.start_server()
        (self.home / "bot-menu").touch()
        args = (*ACC, "--view", "detail", "inspect", "@example", "62", "--with-version")
        old = self.invoke(*args)["data"]
        version = old.pop("target_version")
        (self.home / "swap-callback").touch()
        new = self.invoke(*args)["data"]
        self.assertNotEqual(version, new.pop("target_version"))
        self.assertEqual(old, new)
        self.assertNotIn("PRIVATE_", str(new))
        out = self.invoke(*ACC, "react", "@example", "62", "set", "🔥", "--expect-version", version,
                          "--dry-run", code=1)
        self.assertEqual(out["error"]["code"], "TARGET_CHANGED")
        self.assertFalse((self.home / "writes").exists())

    def test_quality_changed_reaction_target(self):
        self.start_server()
        args = (*ACC, "react", "@example", "62", "set", "🔥")
        plan = self.invoke(*args, "--dry-run")["data"]
        self.approve(plan["plan_id"])
        (self.home / "bot-menu").touch()
        err = self.invoke(*args, "--execute", plan["plan_id"], code=1)["error"]
        self.assertEqual(err["code"], "SCOPE_CHANGED")
        self.assertFalse((self.home / "writes").exists())

    def test_react(self):
        self.start_server()
        args = (*ACC, "react", "@example", "62", "set", "🔥")
        plan = self.invoke(*args, "--dry-run")["data"]
        self.assertEqual(plan["effect"]["before"], ["👌"])
        self.assertFalse((self.home / "writes").exists())
        key = plan["plan_id"]
        self.approve(key)
        result = self.invoke(*args, "--execute", key)["data"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["mine"], ["🔥"])
        self.invoke(*args, "--execute", key, code=1)
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_custom_text(self):
        self.start_server()
        text = "🌱 {emoji:" + EID + "}"
        args = (*ACC, "send", "@example", text, "--custom-emoji")
        plan = self.invoke(*args, "--dry-run")["data"]
        self.assertEqual(plan["effect"]["text"], "🌱 👋")
        self.assertEqual(plan["effect"]["custom_emoji"], [dict(id=EID, offset=3, length=2)])
        self.approve(plan["plan_id"])
        self.assertEqual(self.invoke(*args, "--execute", plan["plan_id"])["data"]["verification"], "custom_emoji")

    def test_reject_unrelated_or_incomplete_assets(self):
        self.start_server()
        args = ("--account", "work", "emoji", "@example", "62", "--id", EID)
        for flag, code in [("other-id", "EMOJI_NOT_FOUND"), ("no-thumb", "NO_PREVIEW"),
                           ("short-file", "INCOMPLETE_DOWNLOAD")]:
            (self.home / flag).touch()
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], code)
            (self.home / flag).unlink()
        self.assertEqual(self.invoke(*args, "--max-bytes", "1", code=1)["error"]["code"], "SIZE_LIMIT")
        self.assertFalse(list((self.home / "downloads").glob("*")))
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["thumb"])

    def test_partial_and_changed_choices(self):
        self.start_server()
        args = (*ACC, "react", "@example", "62")
        for mode, value, code in [("add", "🔥", "REACTION_LIMIT"), ("set", "paid", "INVALID_ARGUMENT"),
                                  ("set", "😅", "REACTION_NOT_ALLOWED"), ("remove", "🔥", "NO_CHANGE")]:
            self.assertEqual(self.invoke(*args, mode, value, "--dry-run", code=1)["error"]["code"], code)
        (self.home / "partial-choices").touch()
        self.assertIsNone(self.invoke(*ACC, "reactions", "@example", "62")["data"]["mine"])
        send = (*args, "set", "🔥")
        self.assertEqual(self.invoke(*send, "--dry-run", code=1)["error"]["code"], "REACTIONS_INCOMPLETE")
        (self.home / "partial-choices").unlink()
        key = self.invoke(*send, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "selected").write_text(EID)
        self.assertEqual(self.invoke(*send, "--execute", key, code=1)["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse((self.home / "writes").exists())

    def test_remove_last_then_add_and_preserve(self):
        (self.home / "premium").touch()
        self.start_server()
        for mode, value, expected in [("remove", "👌", []), ("add", "🔥", ["🔥"]), ("add", "👌", ["🔥", "👌"])]:
            args = (*ACC, "react", "@example", "62", mode, value)
            key = self.invoke(*args, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            out = self.invoke(*args, "--execute", key)
            self.assertEqual(out["data"]["mine"], expected)
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 3)

    def test_text_not_downgraded(self):
        self.start_server()
        args = (*ACC, "send", "@example", "🌱 {emoji:" + EID + "}")
        self.assertEqual(self.invoke(*args, "--dry-run")["data"]["effect"]["text"], args[-1])
        (self.home / "locked").touch()
        custom = (*args, "--custom-emoji")
        self.assertEqual(self.invoke(*custom, "--dry-run", code=1)["error"]["code"], "PREMIUM_REQUIRED")
        (self.home / "premium").touch()
        key = self.invoke(*custom, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "drop-emoji").touch()
        self.assertEqual(self.invoke(*custom, "--execute", key, code=1)["error"]["code"], "SUBMITTED_UNVERIFIED")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_native_rich_emoji(self):
        data = self.invoke(*ACC, "reactions", "@example", "60")["data"]
        self.assertEqual(data["custom_emoji"], [dict(id=EID, source="rich", fallback="📚")])
        self.assertFalse((self.home / "emoji-lookups").exists())
        info = self.invoke("--account", "work", "emoji", "@example", "60", "--id", EID)["data"]
        self.assertEqual(Path(info["path"]).read_bytes(), sample("webp"))