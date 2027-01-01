from .base import OfflineCase


class DialogTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_complete_dialogs(self):
        (self.home / "raw-dialogs").touch()
        self.start_server()
        for command in ("dialogs", "unread"):
            brief = self.invoke("--view", "brief", command)
            self.assertEqual(brief["meta"]["folders"]["main"], dict(reported=3, scanned=3))
            self.assertFalse(brief["meta"]["partial"])
            self.assertEqual([d["top_message_id"] for d in brief["data"]], ["41", "45", "42"])
            detail = self.invoke("--view", "detail", command)["data"]
            self.assertEqual([d.pop("top_message")["text"] for d in detail], ["private", "marked", "latest"])
            self.assertEqual(brief["data"], detail)
        self.assertEqual(len((self.home / "inbox-calls").read_text().splitlines()), 4)
        self.assertFalse((self.home / "redundant-count").exists())

    def test_pin_order_and_resume(self):
        self.start_server()
        cmd = ("--view", "brief", "dialogs", "--folder", "all")
        first = self.invoke(*cmd, "--limit", "2")
        self.assertEqual(first["meta"]["transport"], "ipc")
        self.assertEqual([d["id"] for d in first["data"]], ["11", "12"])
        self.assertTrue(first["meta"]["has_more"])
        cursor = first["meta"]["next_cursor"]
        rest = self.invoke(*cmd, "--cursor", cursor)
        self.assertEqual([d["id"] for d in rest["data"]], ["20", "21"])
        self.assertIsNone(rest["meta"]["has_more"])
        self.assertTrue(rest["meta"]["partial"])
        self.assertEqual(rest["meta"]["folders"]["archive"]["reported"], 3)
        self.assertEqual(rest["data"][0]["folder"], "archive")
        self.assertEqual(self.invoke("dialogs", "--cursor", cursor, code=1)["error"]["code"], "INVALID_CURSOR")

    def test_filters_and_scan_limit(self):
        pins = self.invoke("dialogs", "--folder", "all", "--pinned-only")
        self.assertEqual([d["id"] for d in pins["data"]], ["11", "20"])
        unread = self.invoke("unread", "--folder", "all", "--type", "private")
        self.assertEqual([d["id"] for d in unread["data"]], ["12", "20", "21"])
        self.assertTrue(unread["data"][-1]["marked_unread"])
        self.assertEqual(self.invoke("dialogs", "--type", "channel")["data"], [])
        short = self.invoke("unread", "--scan-limit", "1")
        self.assertTrue(short["meta"]["partial"])
        self.assertIsNone(short["meta"]["has_more"])
        self.assertEqual(self.invoke("unread", "--limit", "0", code=1)["error"]["code"], "INVALID_ARGUMENT")

    def test_mentions_and_pinned_are_messages(self):
        for command, mid in [("pinned", "44"), ("mentions", "45")]:
            result = self.invoke(command, "@example")
            self.assertEqual(result["data"][0]["id"], mid)
            self.assertEqual(result["data"][0]["chat_id"], "-1001234567890")
            self.assertEqual(result["meta"]["senders"]["12345678901234567"]["name"], "مینا")
