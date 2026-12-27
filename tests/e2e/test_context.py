from .base import OfflineCase


class ContextTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_resolve_checks_both_link_types(self):
        self.start_server()
        for link in ("https://t.me/example/42", "https://t.me/c/1234567890/7/42"):
            result = self.invoke("--account", "work", "resolve", link)
            self.assertEqual(result["meta"]["transport"], "ipc")
            self.assertEqual(result["data"]["chat"]["id"], "-1001234567890")
            self.assertEqual(result["data"]["message_id"], "42")
            self.assertEqual(result["data"]["topic_id"], "7")
        for url, code in [("https://t.me/example/8/42", "TOPIC_MISMATCH"),
                          ("https://t.me/example/40", "NOT_FOUND"),
                          ("https://t.me/example/51", "TARGET_MISMATCH")]:
            self.assertEqual(self.invoke("resolve", url, code=1)["error"]["code"], code)

    def test_partial_context_direct_and_daemon(self):
        (self.home / "context-gap").touch()
        args = ("--json", "--view", "detail", "context", "https://t.me/example/7/42",
                "--parents", "3", "--around", "2")
        direct = self.invoke("--direct", *args)
        self.start_server()
        ipc = self.invoke(*args)
        self.assertEqual(direct["data"], ipc["data"])
        self.assertEqual(ipc["meta"]["transport"], "ipc")
        self.assertTrue(ipc["meta"]["partial"])
        result = ipc["data"]
        self.assertEqual(result["target"]["file"]["name"], "file-42.pdf")
        self.assertEqual(result["target"]["id"], "42")
        self.assertEqual([item["id"] for item in result["parents"]], ["41"])
        self.assertEqual(result["unavailable"], [{"role": "parent", "id": "40", "code": "NOT_FOUND"}])
        self.assertEqual([item["id"] for item in result["after"]], ["43", "44"])
        self.assertEqual(result["before"], [])
        self.assertEqual(result["senders"][result["target"]["sender_id"]]["name"], "مینا")
        self.assertFalse((self.home / "writes").exists())

    def test_target_only_and_bounds(self):
        url = "t.me/c/1234567890/42"
        result = self.invoke("context", url, "--around", "0", "--parents", "0")
        self.assertEqual(result["meta"]["view"], "brief")
        self.assertFalse(result["meta"]["partial"])
        self.assertNotIn("file", result["data"]["target"])
        self.assertEqual(result["data"]["parents"], [])
        for arg in ("--parents", "--around"):
            self.assertEqual(self.invoke("context", url, arg, "200", code=1)["error"]["code"], "INVALID_ARGUMENT")
