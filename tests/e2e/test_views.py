import json

from .base import OfflineCase


def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())


class ViewTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_quality_explicit_omission(self):
        result = self.invoke("--view", "brief", "history", "@example", "--fields", "id,text")
        self.assertEqual(result["meta"]["omitted_body"], ["caption", "rich_text"])
        self.assertEqual(set(result["data"][0]), {"id"})

    def test_auto_view_paging_and_rich(self):
        cmd = ("--agent", "--account", "work", "--view", "auto", "history", "@example", "--limit", "5")
        direct = self.invoke(*cmd)
        self.assertEqual(direct["meta"]["view"], "auto")
        self.assertEqual(direct["data"][0]["file"]["name"], "file-49.pdf")
        self.assertNotIn("FILE_FIXTURE", str(direct))
        self.start_server()
        self.assertEqual(self.invoke(*cmd)["data"], direct["data"])
        first = self.invoke(*cmd, "--max-bytes", str(size(direct["data"][:2])))
        second = self.invoke(*cmd, "--cursor", first["meta"]["next_cursor"], "--max-bytes",
                             str(size(direct["data"][2:])))
        self.assertEqual(first["data"] + second["data"], direct["data"])
        narrow = self.invoke(*cmd, "--fields", "id,caption")
        self.assertEqual(set(narrow["data"][0]), {"id", "caption"})
        rich = self.invoke("--view", "auto", "history", "@rich")["data"]
        self.assertTrue(any(r.get("rich_message") for r in rich))
        from tgharness.core.budget import ROOT, encoding
        if (ROOT / "o200k_base.json").exists():
            page = self.invoke(*cmd, "--max-tokens", "750")
            encoded = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
            self.assertLessEqual(len(encoding("o200k_base").encode_ordinary(encoded)), 750)
            self.assertTrue(page["meta"]["truncated"])
            self.assertEqual(page["data"], direct["data"][:len(page["data"])])
        self.assertFalse((self.home / "writes").exists())

    def test_agent_projection(self):
        cmd = ("history", "@example")
        raw = self.invoke(*cmd)
        self.assertEqual(raw["data"][0]["id"], 49)
        brief = self.invoke("--view", "brief", *cmd)
        detail = self.invoke("--view", "detail", *cmd)
        self.assertLessEqual(size(brief) * 2, size(raw))
        for result in (brief, detail):
            self.assertNotIn("PRIVATE_FIXTURE", str(result))
            self.assertNotIn("FILE_FIXTURE", str(result))
            self.assertEqual(result["meta"]["chat"]["id"], "-1001234567890")
            self.assertEqual(len(result["meta"]["senders"]), 1)
            item = result["data"][0]
            self.assertEqual(item["id"], "49")
            self.assertEqual(item["sender_id"], "12345678901234567")
            self.assertEqual(item["caption"], "👋 می‌رسیم")
            self.assertEqual(item["reply_to"], "48")
            self.assertEqual(item["topic_id"], "7")
            self.assertEqual(item["media"], "document")
            self.assertEqual(item["date"], "2025-01-02T12:30:00+00:00")
        self.assertNotIn("file", brief["data"][0])
        self.assertEqual(item["entities"][0]["offset"], 3)
        self.assertEqual(item["file"]["name"], "file-49.pdf")
        self.assertEqual(item["file"]["size"], 9000)
        self.assertEqual(item["album_id"], "9999999999999999")
        self.assertEqual(item["forward"]["sender"]["name"], "مینا")
        self.assertEqual(item["reactions"], [{"emoji": "👌", "count": 2}])
        self.assertEqual(item["link"], "https://t.me/example/7/49")

    def test_fields_and_byte_budget(self):
        cmd = ("--view", "brief", "history", "@example")
        result = self.invoke(*cmd, "--fields", "id,caption")
        self.assertEqual(set(result["data"][0]), {"id", "caption"})
        self.assertNotIn("senders", result["meta"])
        invalid = self.invoke(*cmd, "--fields", "phone_number", code=1)
        self.assertEqual(invalid["error"]["code"], "INVALID_FIELDS")
        page = self.invoke(*cmd, "--max-bytes", "520")
        self.assertLessEqual(size(page["data"]), 520)
        self.assertTrue(page["meta"]["truncated"])
        self.assertTrue(page["meta"]["has_more"])
        self.assertIn("warning", page["meta"])
        second = self.invoke(*cmd, "--cursor", page["meta"]["next_cursor"])
        self.assertEqual(page["data"] + second["data"], self.invoke(*cmd)["data"])

    def test_search_token_budget_continues_without_loss(self):
        from tgharness.core.budget import ROOT, encoding
        cmd = ("--agent", "--account", "work", "search", "@example", "میرسیم", "--local", "--refs")
        if not (ROOT / "o200k_base.json").exists():
            err = self.invoke(*cmd, "--max-tokens", "600", code=1)
            self.assertEqual(err["error"]["code"], "TOKENIZER_UNAVAILABLE")
            return
        self.start_server()
        full = self.invoke(*cmd)["data"]
        collected = []
        for _ in range(2):
            cursor = [] if not collected else ["--cursor", page["meta"]["next_cursor"]]
            bypass = [] if collected else ["--no-rate-limit"]
            page = self.invoke(*bypass, *cmd, *cursor, "--max-tokens", "600")
            meta = page["meta"]
            payload = json.dumps(page, ensure_ascii=False, separators=(",", ":"))
            actual = len(encoding("o200k_base").encode_ordinary(payload))
            self.assertEqual(meta["tokens"], actual)
            self.assertLessEqual(actual, 600)
            self.assertEqual(meta["operation"], "search")
            self.assertNotIn("_page", payload)
            self.assertTrue(meta["next_cursor"].startswith("p1."))
            self.assertTrue(meta["truncated"])
            collected.extend(page["data"])
        rest = self.invoke(*cmd, "--cursor", meta["next_cursor"])
        self.assertEqual(collected + rest["data"], full)
        self.assertEqual(len(full), 20)
        err = self.invoke(*cmd, "--max-tokens", "10", code=1)
        self.assertEqual(err["error"]["code"], "ITEM_TOO_LARGE")

    def test_search_budget_validation(self):
        for flags in [("--tokenizer", "cl100k_base"), ("--max-tokens", "0"), ("--max-tokens", "262145")]:
            err = self.invoke("search", "@example", "q", *flags, code=1)
            self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
