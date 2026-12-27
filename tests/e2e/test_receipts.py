from .base import OfflineCase


class ReceiptTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.send = ("--agent", "--account", "work", "send", "@example", "سلام", "--topic", "7",
                     "--reply-to", "42", "--silent")

    def test_read_only(self):
        self.assertEqual(self.invoke("--agent", "me")["data"]["id"], 101)
        for args in [self.send[:6], ("send", "@example", "hi"), ("--agent", "delete", "1", "2"),
                     ("--agent", "python", "return 1"), ("--agent", "account", "disable", "work")]:
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "READ_ONLY")
        self.assertFalse((self.home / "writes").exists())

    def test_preview(self):
        for target in [(), ("--all-accounts",), ("--accounts", "home,work")]:
            err = self.invoke("--agent", *target, "send", "@example", "hi", "--dry-run", code=1)
            self.assertEqual(err["error"]["code"], "ACCOUNT_REQUIRED")
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            result = self.invoke(*self.send, "--dry-run")
            self.assertEqual(result["meta"]["transport"], transport)
            self.assertEqual(result["meta"]["account"], "work")
            data = result["data"]
            self.assertEqual(data["status"], "pending")
            self.assertEqual(data["effect"], {"operation": "send", "account": "work", "sender_id": "202",
                "target": "@example", "chat_id": "-1001234567890", "text": "سلام", "reply_to": 42,
                "topic": 7, "silent": True, "parse_mode": "disabled", "link_preview": False})
            self.assertTrue(data["expires_at"])
            self.assertTrue(data["plan_id"])
        self.assertFalse((self.home / "writes").exists())

    def test_operator_only(self):
        key = self.invoke(*self.send, "--dry-run")["data"]["plan_id"]
        for flags in (("--agent",), ("--json",), ()):
            self.assertEqual(self.invoke(*flags, "approve", key, code=1)["error"]["code"], "LOCAL_TERMINAL_REQUIRED")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "pending")
        self.approve(key)
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "approved")
        self.assertFalse((self.home / "writes").exists())
