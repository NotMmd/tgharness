"""Single-message native Telegram transfers, no live account or network."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
FORWARD = ("forward-message", "@example", "-77", "81", "--topic", "7")
COPY = ("copy-message", *FORWARD[1:])


class Transfers(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "120", "--per-chat", "8")
        self.writes = self.home / "writes"

    def preview(self, args):
        return self.invoke(*ACC, *args, "--dry-run")["data"]

    def test_forward(self):
        plan = self.preview(FORWARD)
        self.assertEqual(plan["effect"]["attribution"], "preserve")
        self.assertEqual(plan["effect"]["from_chat_id"], "-77")
        self.assertEqual(plan["effect"]["chat_id"], "-1001234567890")
        self.assertEqual(plan["effect"]["content"]["text"], "سلام 🌱")
        self.assertFalse(self.writes.exists())
        self.start_server()
        key = plan["plan_id"]
        self.approve(key)
        data = self.invoke(*ACC, *FORWARD, "--execute", key)["data"]
        self.assertEqual((data["status"], data["message_id"]), ("verified", "91"))
        self.assertEqual(data["attribution"], "preserve")
        self.assertNotIn("سلام", str(data))
        self.invoke(*ACC, *FORWARD, "--execute", key, code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["forward"])

    def test_copy_photo(self):
        self.start_server()
        (self.home / "photo").touch()
        plan = self.preview(COPY)
        self.assertEqual(plan["effect"]["attribution"], "remove")
        self.assertEqual(plan["effect"]["content"]["media"]["id"], "777")
        self.assertNotIn("file_reference", str(plan))
        self.assertNotIn("access_hash", str(plan))
        key = plan["plan_id"]
        self.approve(key)
        data = self.invoke(*ACC, *COPY, "--execute", key)["data"]
        self.assertEqual((data["status"], data["attribution"]), ("verified", "remove"))
        self.assertEqual(self.writes.read_text().splitlines(), ["copy"])

    def test_denied(self):
        self.start_server()
        for flag, code in [("protected-chat", "PROTECTED_CONTENT"), ("protected-message", "PROTECTED_CONTENT"),
                           ("wrong-source", "TARGET_MISMATCH"), ("missing-source", "NOT_FOUND"),
                           ("restricted", "ACCESS_DENIED"), ("wrong-self", "ACCESS_DENIED")]:
            marker = self.home / flag
            marker.touch()
            for action in (COPY, FORWARD):
                error = self.invoke(*ACC, *action, "--dry-run", code=1)["error"]
                self.assertEqual(error["code"], code, flag)
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def test_recheck(self):
        self.start_server()
        for flag in ("changed", "protected-message", "restricted", "switch-operation"):
            key = self.preview(FORWARD)["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            args = COPY if flag == "switch-operation" else FORWARD
            self.invoke(*ACC, *args, "--execute", key, code=1)
            marker.unlink()
            self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
        self.assertFalse(self.writes.exists())

    def test_unverified_forward(self):
        self.check_unverified(FORWARD, ("bad-header", "no-map"))

    def test_unverified_copy(self):
        self.check_unverified(COPY, ("bad-header", "swapped", "transfer-timeout"))

    def check_unverified(self, action, flags):
        # Each case needs a preview, execution and replay within the fixture's burst budget.
        self.start_server()
        for count, flag in enumerate(flags, 1):
            (self.home / "photo").touch()
            key = self.preview(action)["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            args = (*ACC, *action, "--execute", key)
            out = self.invoke(*args, code=1)
            expected = "outcome_unknown" if flag in ("no-map", "transfer-timeout") else "submitted_unverified"
            self.assertIsNotNone(out["data"], out["error"])
            self.assertEqual(out["data"]["status"], expected)
            self.assertFalse(out["error"]["retryable"])
            marker.unlink()
            self.invoke(*args, code=1)
            self.assertEqual(len(self.writes.read_text().splitlines()), count)

    def test_private_access(self):
        self.start_server()
        for flag in ("peer-protection", "my-protection", "blocked", "paid"):
            marker = self.home / flag
            marker.touch()
            origin = flag.endswith("protection")
            args = ("copy-message", "@example", "73", "81") if origin else ("forward-message", "73", "-77", "81")
            out = self.invoke(*ACC, *args, "--dry-run", code=1)
            self.assertEqual(out["error"]["code"], "PROTECTED_CONTENT" if origin else "ACCESS_DENIED", out)
            marker.unlink()
        self.assertFalse((self.home / "source-read").exists())
        self.assertFalse(self.writes.exists())

    def test_doc_and_sender(self):
        self.start_server()
        (self.home / "document").touch()
        plan = self.preview(COPY)
        self.assertEqual(plan["effect"]["content"]["media"].get("name"), "note.txt")
        key = plan["plan_id"]
        self.approve(key)
        (self.home / "other-sender").touch()
        out = self.invoke(*ACC, *COPY, "--execute", key, code=1)
        self.assertEqual(out["data"]["status"], "submitted_unverified")