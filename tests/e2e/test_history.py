from .base import OfflineCase


class HistoryTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_short_forward_history(self):
        (self.home / "short-history").touch()
        args = ("--account", "work", "--view", "brief", "history", "me", "--reverse", "--min-id", "10")
        first = self.invoke("--direct", *args, "--limit", "5")
        self.assertEqual([int(row["id"]) for row in first["data"]], list(range(11, 16)))
        self.assertTrue(first["meta"]["has_more"])
        self.start_server()
        rest = self.invoke(*args, "--cursor", first["meta"]["next_cursor"])
        self.assertEqual([int(row["id"]) for row in rest["data"]], list(range(16, 25)))
        self.assertFalse(rest["meta"]["has_more"])

    def test_token_budget(self):
        import json
        from pathlib import Path
        import sys
        root = Path(sys.prefix) / "share" / "tgharness"
        args = ("--json", "--agent", "--view", "brief", "history", "@example")
        if not (root / "o200k_base.json").exists():
            err = self.invoke(*args, "--max-tokens", "450", code=1)
            self.assertEqual(err["error"]["code"], "TOKENIZER_UNAVAILABLE")
            return
        from tgharness.core.budget import encoding
        self.start_server()
        original = self.invoke(*args)
        self.assertNotIn("tokens", original["meta"])
        page = self.invoke(*args, "--max-tokens", "450")
        self.assertEqual(page["meta"]["tokenizer"], "o200k_base")
        self.assertTrue(page["meta"]["truncated"])
        self.assertTrue(page["meta"]["next_cursor"])
        text = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
        actual = len(encoding("o200k_base").encode_ordinary(text))
        self.assertEqual(page["meta"]["tokens"], actual)
        self.assertLessEqual(actual, 450)
        self.assertEqual(page["data"], original["data"][:len(page["data"])])
        rest = self.invoke(*args, "--cursor", page["meta"]["next_cursor"])
        self.assertEqual(page["data"] + rest["data"], original["data"])

    def test_token_budget_input_checks(self):
        for pre, extra in [((), ("--max-tokens", "400")), (("--view", "brief"), ("--tokenizer", "cl100k_base")),
                           (("--view", "brief"), ("--max-tokens", "-1")),
                           (("--view", "detail"), ("--max-tokens", "262145")),
                           (("--view", "brief", "--all-accounts"), ("--max-tokens", "500"))]:
            with self.subTest(flags=(pre, extra)):
                err = self.invoke(*pre, "history", "123", *extra, code=1)
                self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")

    def test_token_budget_reverse_fields_rich_and_empty(self):
        import sys
        from pathlib import Path
        if not (Path(sys.prefix) / "share/tgharness/o200k_base.json").exists():
            self.skipTest("prepare the optional tokenizer to check projected pages")
        cmd = ("--view", "brief", "history", "@example", "--reverse", "--fields", "caption")
        first = self.invoke(*cmd, "--max-tokens", "285")
        self.assertEqual(first["meta"]["transport"], "direct")
        self.assertTrue(first["meta"]["next_cursor"])
        self.assertNotIn("_page_ids", first["meta"])
        self.assertEqual(first["data"][0], {"caption": "👋 می‌رسیم"})
        self.start_server()
        rest = self.invoke(*cmd, "--cursor", first["meta"]["next_cursor"])
        self.assertEqual(len(first["data"]) + len(rest["data"]), 20)
        small = self.invoke(*cmd, "--max-tokens", "20", code=1)
        self.assertEqual(small["error"]["code"], "ITEM_TOO_LARGE")
        self.assertIsNone(small["data"])
        empty = self.invoke(*cmd, "--min-id", "50", "--max-tokens", "300")
        self.assertEqual(empty["data"], [])
        self.assertFalse(empty["meta"]["has_more"])
        rich = ("--view", "detail", "history", "@rich")
        regular = self.invoke(*rich)["data"]
        self.assertEqual(self.invoke(*rich, "--max-tokens", "2000")["data"], regular)
        capped = self.invoke("--view", "brief", "history", "@example", "--max-bytes", "520", "--max-tokens", "700")
        self.assertIn("byte", capped["meta"]["warning"])
        self.assertLessEqual(capped["meta"]["tokens"], 700)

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

    def test_stable_source_across_cursor_42(self):
        self.start_server()
        args = ("--view", "brief", "history", "@example")
        full = self.invoke(*args)["data"]
        first = self.invoke(*args, "--limit", "8")
        self.assertEqual(first["data"][-1]["id"], "42")
        rest = self.invoke(*args, "--cursor", first["meta"]["next_cursor"])
        self.assertEqual([r["id"] for r in first["data"] + rest["data"]], [r["id"] for r in full])
        self.assertEqual(first["data"] + rest["data"], full)

    def test_reverse_pages(self):
        first = self.invoke("history", "123", "--reverse", "--limit", "1")
        second = self.invoke("history", "123", "--reverse", "--cursor", first["meta"]["next_cursor"])
        self.assertEqual([m["id"] for m in first["data"] + second["data"]], [41, 42])
