"""Exercise unsent, scoped Telegram drafts through real CLI and IPC."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
TOPIC = ("@example", "--topic", "7")


class Drafts(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.writes = self.home / "writes"
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "120", "--per-chat", "8")

    def test_scoped_reads(self):
        snap = self.invoke("--direct", *ACC, "draft", *TOPIC)["data"]
        self.assertEqual((snap["chat_id"], snap["topic"], snap["text"]), ("-1001234567890", 7, "سلام 🌱"))
        self.assertTrue(snap["exists"] and snap["editable"] and snap["version"])
        self.start_server()
        self.assertEqual(snap, self.invoke(*ACC, "draft", *TOPIC)["data"])
        other = self.invoke("--agent", "--account", "home", "draft", *TOPIC)["data"]
        self.assertNotEqual(other["version"], snap["version"])
        self.assertEqual(other["text"], "home")
        self.assertFalse(self.invoke(*ACC, "draft", "73")["data"]["exists"])
        for args in (("@example",), ("73", "--topic", "7"), ("@example", "--topic", "0")):
            self.invoke(*ACC, "draft", *args, code=1)
        for flag in ("wrong-peer", "wrong-topic", "short-topic", "absent-row"):
            marker = self.home / flag
            marker.touch()
            error = self.invoke(*ACC, "draft", *TOPIC, code=1)
            self.assertEqual(error["error"]["code"], "DRAFT_UNAVAILABLE")
            self.assertNotIn("سلام", str(error))
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def execute(self, args):
        plan = self.invoke(*ACC, *args, "--dry-run")["data"]
        self.assertFalse(plan["effect"]["sends_message"])
        self.approve(plan["plan_id"])
        data = self.invoke(*ACC, *args, "--execute", plan["plan_id"])["data"]
        self.assertEqual(data["status"], "verified")
        self.assertNotIn("message_id", data)
        self.assertFalse(data["sends_message"])
        return data

    def test_create_plain(self):
        self.start_server()
        text = "  🌱 **plain**\nبعدا  "
        args = ("save-draft", "73", text)
        data = self.execute(args)
        self.assertEqual(data["verification"], "draft_saved")
        self.assertNotIn("plain", str(self.invoke("receipt", data["plan_id"])))
        row = self.invoke(*ACC, "draft", "73")["data"]
        self.assertEqual(row["text"], text)
        self.assertEqual(row["version"], data["version"])
        self.assertEqual(self.invoke(*ACC, *args, "--dry-run", code=1)["error"]["code"], "DRAFT_EXISTS")
        self.assertEqual(self.writes.read_text().splitlines(), ["draft:office:73:None"])

    def test_topic_replace_clear(self):
        self.start_server()
        before = self.invoke(*ACC, "draft", *TOPIC)["data"]
        replace = ("save-draft", "@example", "متن جدید", "--topic", "7", "--replace-version", before["version"])
        data = self.execute(replace)
        self.assertNotEqual(before["version"], data["version"])
        self.assertEqual(self.invoke(*ACC, "draft", *TOPIC)["data"]["text"], "متن جدید")
        self.assertFalse(self.invoke(*ACC, "draft", "73")["data"]["exists"])
        self.assertEqual(self.invoke(*ACC, *replace, "--dry-run", code=1)["error"]["code"], "DRAFT_CHANGED")
        cleared = self.execute(("clear-draft", *TOPIC))
        self.assertEqual(cleared["verification"], "draft_cleared")
        self.assertFalse(self.invoke(*ACC, "draft", *TOPIC)["data"]["exists"])
        self.assertEqual(self.invoke(*ACC, "clear-draft", *TOPIC, "--dry-run", code=1)["error"]["code"], "NO_DRAFT")
        self.assertEqual(self.writes.read_text().splitlines(), ["draft:office:-1001234567890:7"] * 2)

    def test_guard_user_edits(self):
        self.start_server()
        version = self.invoke(*ACC, "draft", *TOPIC)["data"]["version"]
        replace = ("save-draft", "@example", "new", "--topic", "7", "--replace-version", version)
        for args, flag in ((replace, "same-date"), (("clear-draft", *TOPIC), "same-content"),
                           (("save-draft", "73", "new"), "new-draft")):
            key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            result = self.invoke(*ACC, *args, "--execute", key, code=1)
            self.assertNotIn("phone-edit", str(result))
            self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
            marker.unlink()
            self.invoke(*ACC, *args, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())

    def test_protected(self):
        self.start_server()
        for flag in ("formatted", "reply", "attachment"):
            marker = self.home / flag
            marker.touch()
            row = self.invoke(*ACC, "draft", *TOPIC)["data"]
            self.assertFalse(row["editable"])
            self.assertNotIn("version", row)
            self.assertTrue(row["protected_fields"])
            self.assertEqual(self.invoke(*ACC, "clear-draft", *TOPIC, "--dry-run", code=1)["error"]["code"], "DRAFT_PROTECTED")
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def test_guard_last_moment(self):
        self.start_server()
        args = ("save-draft", "73", "proposal")
        keys = [self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"] for _ in range(2)]
        for key in keys:
            self.approve(key)
        (self.home / "race").touch()  # changed between preflight and final comparison
        out = self.invoke(*ACC, *args, "--execute", keys[0], code=1)
        self.assertFalse(self.writes.exists())
        self.assertEqual(out["error"]["code"], "DRAFT_CHANGED")
        self.assertEqual(self.invoke("receipt", keys[0])["data"]["status"], "not_applied")
        self.invoke(*ACC, *args, "--execute", keys[1], code=1)
        self.assertFalse(self.writes.exists())

    def test_unknown_never_repeats(self):
        self.start_server()
        for flag, status in (("draft-timeout", "outcome_unknown"), ("no-ack", "outcome_unknown"),
                             ("discard-save", "submitted_unverified")):
            args = ("clear-draft", *TOPIC)
            key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            out = self.invoke(*ACC, *args, "--execute", key, code=1)
            self.assertEqual(out["data"]["status"], status)
            self.assertFalse(out["error"]["retryable"])
            marker.unlink()
            self.invoke(*ACC, *args, "--execute", key, code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["draft:office:-1001234567890:7"] * 3)

    def test_closed_topic_and_account(self):
        self.start_server()
        self.assertEqual(self.invoke("--agent", "draft", *TOPIC, code=1)["error"]["code"], "ACCOUNT_REQUIRED")
        self.assertEqual(self.invoke("--all-accounts", "draft", *TOPIC, code=1)["error"]["code"], "ACCOUNT_REQUIRED")
        key = self.invoke(*ACC, "clear-draft", *TOPIC, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "closed-topic").touch()
        self.assertFalse(self.invoke(*ACC, "draft", *TOPIC)["data"]["editable"])
        self.invoke(*ACC, "clear-draft", *TOPIC, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())

    def test_stdin_and_concurrent_plans(self):
        import subprocess
        self.start_server()
        text = "  سلام\r\n--execute\n"
        keys = []
        self.options.update(stdin=None, input=text)
        for _ in range(2):
            plan = self.invoke(*ACC, "save-draft", "73", "--text-stdin", "--dry-run")["data"]
            self.assertEqual(plan["effect"]["text"], text)
            keys.append(plan["plan_id"])
        del self.options["input"]
        self.options["stdin"] = subprocess.DEVNULL
        for key in keys:
            self.approve(key)
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda key: subprocess.run([*self.cli, *ACC, "save-draft", "73", text,
                                                                 "--execute", key], timeout=20, **self.options), keys))
        self.assertEqual(sorted(r.returncode for r in results), [0, 1])
        self.assertEqual(self.writes.read_text().splitlines(), ["draft:office:73:None"])
        self.assertEqual(self.invoke(*ACC, "draft", "73")["data"]["text"], text)
