import json

from .base import OfflineCase


def size(obj):
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode())


class ViewTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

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
