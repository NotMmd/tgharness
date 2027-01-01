from .base import OfflineCase


class SearchTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_topic_outside_wire_range(self):
        result = self.invoke("search", "@example", "hi", "--topic", str(2**31), code=1)
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")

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

    def test_global_inexact_slice(self):
        (self.home / "global-slice").touch()
        self.start_server()
        for scope in ("archive", "main", "all"):
            result = self.invoke("search-global", "report", "--scope", scope)
            self.assertEqual(len(result["data"]), 2 if scope == "all" else 1)
            meta = result["meta"]
            self.assertEqual(meta["partial"], scope != "archive")
            self.assertIs(meta["has_more"], False if scope == "archive" else None)
            self.assertEqual("warning" in meta, scope != "archive")

    def test_invalid_dates_or_order(self):
        for args in [("--since", "2025-02-30"), ("--until", "2025-01-01T08:00:00"),
                     ("--since", "2025-01-03", "--until", "2025-01-01")]:
            result = self.invoke("search", "@example", "q", *args, code=1)
            self.assertEqual(result["error"]["code"], "INVALID_DATE")

    def test_local_persian_preserves_caption_and_bounds(self):
        (self.home / "persian-search").touch()
        args = ("--agent", "--account", "work", "search", "@example", "میکنم", "--local", "--scan-limit", "4")
        direct = self.invoke("--direct", *args)
        self.start_server()
        result = self.invoke(*args)
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["data"], direct["data"])
        self.assertEqual(result["meta"]["source"], "local_window")
        self.assertEqual(result["meta"]["scanned"], 4)
        self.assertTrue(result["meta"]["partial"])
        self.assertIsNone(result["meta"]["has_more"])
        self.assertEqual([r["id"] for r in result["data"]], ["49", "47"])
        first, second = result["data"]
        self.assertEqual(first["caption"], "📚 مي‌کنم!  ")
        self.assertEqual(first["match"], {"field": "caption", "kind": "normalized"})
        self.assertEqual(second["match"], {"field": "caption", "kind": "literal"})
        self.assertNotIn("PRIVATE_FIXTURE", str(result))
        self.assertNotIn("FILE_FIXTURE", str(result))
        self.assertFalse((self.home / "writes").exists())

    def test_search_refs_and_explanations(self):
        self.start_server()
        args = ("--account", "work", "search-global", "report", "--scope", "all", "--refs", "--explain")
        result = self.invoke(*args)
        self.assertEqual(result["meta"]["source"], "telegram_global")
        self.assertEqual([r["ref"] for r in result["data"]],
                         ["m1:202:-1001234567890:42:7", "m1:202:-1001234567891:42:7"])
        # The server found these; no lexical evidence for 'report' in the caption.
        self.assertEqual([r["match"] for r in result["data"]], [{"kind": "telegram"}] * 2)
        first = self.invoke(*args, "--limit", "1")
        cursor = first["meta"]["next_cursor"]
        err = self.invoke(*args, "--media", "document", "--cursor", cursor, code=1)
        self.assertEqual(err["error"]["code"], "INVALID_CURSOR")
        next_page = self.invoke(*args, "--cursor", cursor)
        self.assertEqual(first["data"] + next_page["data"], result["data"])

    def test_filtered_local_refs_and_cursor(self):
        (self.home / "filtered-search").touch()
        args = ("--account", "work", "search", "@example", "میرسیم", "--local", "--refs", "--from-user",
                "@mina_test", "--topic", "7", "--media", "document", "--since", "2025-01-02", "--until", "2025-01-03")
        self.start_server()
        page = self.invoke(*args, "--limit", "1")
        first = page["data"][0]
        self.assertEqual(first["match"], {"field": "caption", "kind": "normalized"})
        self.assertEqual(self.invoke("--account", "work", "inspect", first["ref"])["data"]["id"], first["id"])
        cursor = page["meta"]["next_cursor"]
        err = self.invoke(*args, "--cursor", cursor, "--scan-limit", "3", code=1)
        self.assertEqual(err["error"]["code"], "INVALID_CURSOR")
        (self.home / "switched").touch()
        err = self.invoke(*args, "--cursor", cursor, code=1)
        self.assertEqual(err["error"]["code"], "INVALID_CURSOR")

    def test_local_input_and_rich_body(self):
        self.start_server()
        for params in [("q", "--scan-limit", "20"), ("q", "--local", "--scan-limit", "101"),
                       ("q", "--local", "--scan-limit", "0"), ("\u200c ", "--local")]:
            err = self.invoke("search", "@example", *params, code=1)
            self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
        row = self.invoke("search", "@rich", "رياضي", "--local")["data"][0]
        self.assertEqual(row["match"]["kind"], "normalized")
        self.assertIn("ریاضی", row["text"])
        self.assertNotIn("رياضي", row["text"])

    def test_telegram_filters_not_local_claims(self):
        for op, kind in [("mentions", "mention"), ("pinned", "pinned")]:
            result = self.invoke(op, "@example", "--refs", "--explain")
            self.assertEqual(result["data"][0]["match"], {"kind": "telegram", "filter": kind})
            self.assertEqual(result["meta"]["source"], "telegram_chat")
        err = self.invoke("--all-accounts", "search", "@example", "q", "--refs", code=1)
        self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")

    def test_near_uses_history_not_id_arithmetic(self):
        self.start_server()
        found = self.invoke("--view", "brief", "search", "@example", "report")["data"][0]
        args = ("--agent", "--account", "work", "search", found["chat_id"], "میکنم", "--local",
                "--near", found["id"], "--before", "2", "--after", "2", "--refs")
        page = self.invoke(*args)
        self.assertEqual((self.home / "near-reads").read_text().splitlines(), ["42 -3 5"])
        self.assertEqual([m["id"] for m in page["data"]], ["68", "21"])
        self.assertEqual(page["data"][0]["text"], "📚 مي‌کنم!  ")
        self.assertEqual(page["meta"]["source"], "local_near")
        self.assertEqual(page["meta"]["anchor_id"], "42")
        self.assertEqual(page["meta"]["scanned"], 4)
        self.assertFalse(page["meta"]["scan_incomplete"])
        self.assertNotIn("PRIVATE_ANCHOR", str(page))
        first = self.invoke(*args, "--limit", "1")
        cursor = first["meta"]["next_cursor"]
        rest = self.invoke(*args, "--cursor", cursor)
        self.assertEqual(first["data"] + rest["data"], page["data"])
        self.assertFalse((self.home / "writes").exists())

    def test_near_bounds_and_missing_anchor(self):
        self.start_server()
        cmd = ("--agent", "search", "@example", "میکنم", "--local", "--near", "42")
        for extra in [("--before", "-1"), ("--after", "50"), ("--before", "0", "--after", "0"),
                      ("--scan-limit", "10"), ("--media", "document"), ("--from-user", "me")]:
            err = self.invoke(*cmd, *extra, code=1)
            self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "near-reads").exists())
        err = self.invoke(*cmd[:-1], "41", code=1)
        self.assertEqual(err["error"]["code"], "NOT_FOUND")
        page = self.invoke(*cmd, "--before", "0", "--after", "4")
        self.assertEqual([m["id"] for m in page["data"]], ["90", "68"])
        self.assertTrue(page["meta"]["scan_incomplete"])
        self.assertEqual(page["meta"]["before"], 0)
        self.assertEqual(page["meta"]["after"], 3)
        self.assertIsNone(page["meta"]["has_more"])

    def test_server_search_continues_from_last_retained_row(self):
        from tgharness.core.budget import ROOT
        if not (ROOT / "o200k_base.json").exists():
            # The missing-tokenizer branch is covered by test_views.
            return
        cmd = ("--agent", "--account", "work", "--view", "detail", "search", "@example", "match", "--refs")
        full = self.invoke(*cmd)["data"]
        self.start_server()
        flags, rows = [], []
        for i in range(3):
            result = self.invoke(*cmd, *flags, "--max-tokens", "600")
            meta = result["meta"]
            self.assertLessEqual(meta["tokens"], 600)
            self.assertNotIn("_page_resume", meta)
            rows.extend(result["data"])
            if i < 2:
                self.assertTrue(meta["truncated"])
                flags = ["--cursor", meta["next_cursor"]]
        self.assertIsNone(meta["next_cursor"])
        self.assertEqual(rows, full)
