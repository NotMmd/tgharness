from .base import OfflineCase


class SearchTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_combined_server_filters_and_cursor(self):
        self.start_server()
        cmd = ("--view", "detail", "search", "@example", "طرح", "--from-user", "@mina_test",
               "--topic", "7", "--media", "document", "--since", "2025-01-02T03:30:00+03:30",
               "--until", "2025-01-03")
        page = self.invoke(*cmd, "--limit", "1")
        self.assertEqual(page["data"][0]["file"]["name"], "file-42.pdf")
        self.assertEqual(page["meta"]["transport"], "ipc")
        cursor = page["meta"]["next_cursor"]
        rest = self.invoke(*cmd, "--cursor", cursor)
        self.assertEqual([item["id"] for item in rest["data"]], ["41", "39"])
        self.assertFalse(rest["meta"]["has_more"])
        self.assertEqual(self.invoke("search", "@example", "empty")["data"], [])
        denied = self.invoke("search", "@example", "denied", code=1)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")

    def test_scope_and_duplicate_ids(self):
        required = self.invoke("--json", "search-global", "report", code=2)
        self.assertEqual(required["error"]["code"], "INVALID_ARGUMENT")
        data = self.invoke("search-global", "report", "--scope", "all")["data"]
        self.assertEqual([(m["chat_id"], m["id"]) for m in data],
                         [("-1001234567890", "42"), ("-1001234567891", "42")])
        self.assertEqual(len(self.invoke("search-global", "report", "--scope", "archive")["data"]), 1)

    def test_invalid_dates_or_order(self):
        for args in [("--since", "2025-02-30"), ("--until", "2025-01-01T08:00:00"),
                     ("--since", "2025-01-03", "--until", "2025-01-01")]:
            result = self.invoke("search", "@example", "q", *args, code=1)
            self.assertEqual(result["error"]["code"], "INVALID_DATE")
