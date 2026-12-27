from .base import OfflineCase


class HistoryTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_exact_and_empty_and_scheduled(self):
        self.start_server()
        self.assertEqual(self.invoke("history", "123", "--scheduled")["data"][0]["id"], 99)
        for extra, count in [((), 2), (("--min-id", "50"), 0)]:
            page = self.invoke("history", "123", "--limit", "2", *extra)
            self.assertEqual(len(page["data"]), count)
            self.assertIs(page["meta"]["has_more"], False)
            self.assertIsNone(page["meta"]["next_cursor"])

    def test_resume_and_scope(self):
        first = self.invoke("history", "123", "--limit", "1")
        self.assertIs(first["meta"]["has_more"], True)
        self.assertFalse(first["meta"]["truncated"])
        cursor = first["meta"]["next_cursor"]
        second = self.invoke("history", "123", "--cursor", cursor)
        self.assertEqual([m["id"] for m in second["data"]], [41])
        self.assertFalse(second["meta"]["has_more"])
        for args in [("history", "456"), ("--account", "work", "history", "123"),
                     ("history", "123", "--reverse"), ("history", "123", "--min-id", "2")]:
            result = self.invoke(*args, "--cursor", cursor, code=1)
            self.assertEqual(result["error"]["code"], "INVALID_CURSOR")

    def test_reverse_pages(self):
        first = self.invoke("history", "123", "--reverse", "--limit", "1")
        second = self.invoke("history", "123", "--reverse", "--cursor", first["meta"]["next_cursor"])
        self.assertEqual([m["id"] for m in first["data"] + second["data"]], [41, 42])
