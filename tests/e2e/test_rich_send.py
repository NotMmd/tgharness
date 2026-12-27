import json
from unittest.mock import patch

from .base import OfflineCase


BODY = {"rtl": True, "blocks": [
    {"type": "heading", "text": "گزارش"},
    {"type": "paragraph", "text": [{"type": "bold", "text": "سلام 👋"}, " ",
                                   {"type": "link", "text": "بیشتر", "url": "https://example.org/"}]},
    {"type": "quote", "text": "نقل قول", "caption": "نویسنده"},
    {"type": "table", "header": True, "rows": [["عنوان", "تعداد"], ["درس", "۲"]]},
]}


class RichSendTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")

    def rich(self, *args, body=BODY, code=0):
        with patch.dict(self.options, stdin=None, input=json.dumps(body, ensure_ascii=False)):
            return self.invoke("--agent", "--account", "work", "send-rich", "@example", "--topic", "7",
                               "--reply-to", "42", "--silent", *args, code=code)

    def test_preview(self):
        result = self.rich("--dry-run")["data"]
        self.assertEqual(result["status"], "pending")
        effect = result["effect"]
        self.assertEqual(effect["rich_message"], BODY)
        self.assertEqual(effect["operation"], "send_rich")
        self.assertNotIn("text", effect)
        self.assertEqual((effect["sender_id"], effect["topic"], effect["reply_to"]), ("202", 7, 42))
        self.assertFalse((self.home / "writes").exists())

    def test_reviewed_native_round_trip(self):
        self.start_server()
        plan = self.rich("--dry-run")["data"]["plan_id"]
        self.assertEqual(self.rich("--execute", plan, code=1)["error"]["code"], "APPROVAL_REQUIRED")
        self.approve(plan)
        changed = dict(BODY, rtl=False)
        self.assertEqual(self.rich("--execute", plan, body=changed, code=1)["error"]["code"], "SCOPE_CHANGED")
        result = self.rich("--execute", plan)
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["data"]["verification"], "native_rich_blocks")
        self.assertEqual(result["data"]["message_id"], "108")
        self.assertEqual(self.rich("--execute", plan, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertNotIn("example.org", str(self.invoke("receipt", plan)))
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["native"])
        self.assertTrue((self.home / "rich-read").exists())

    def test_same_text_changed_url_never_verifies_or_retries(self):
        plan = self.rich("--dry-run")["data"]["plan_id"]
        self.approve(plan)
        (self.home / "change-link").touch()
        result = self.rich("--execute", plan, code=1)
        self.assertEqual(result["error"]["code"], "SUBMITTED_UNVERIFIED")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(self.rich("--execute", plan, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["native"])

    def test_no_silent_downgrade(self):
        plan = self.rich("--dry-run")["data"]["plan_id"]
        self.approve(plan)
        (self.home / "drop-rich").touch()
        result = self.rich("--execute", plan, code=1)
        self.assertEqual(result["error"]["code"], "RICH_UNSUPPORTED")
        self.assertFalse((self.home / "writes").exists())
        self.assertEqual(self.invoke("receipt", plan)["data"]["status"], "approved")

    def test_read_budget_is_reserved_before_claim(self):
        self.start_server()
        flags = ("--agent", "--account", "work")
        self.invoke(*flags, "limits-set", "--read", "8")
        plan = self.rich("--dry-run")["data"]["plan_id"]
        self.approve(plan)
        before = self.invoke(*flags, "limits")["data"]["remaining"]
        self.assertEqual(before["read"], 4)
        result = self.rich("--execute", plan, code=1)
        self.assertEqual(result["error"]["code"], "LOCAL_RATE_LIMIT")
        after = self.invoke(*flags, "limits")["data"]["remaining"]
        self.assertEqual(after["write"], before["write"])
        self.assertFalse((self.home / "writes").exists())
        self.assertEqual(self.invoke("receipt", plan)["data"]["status"], "approved")

    def test_invalid_input_stops_before_review(self):
        self.start_server()
        for block in ({"type": "paragraph", "text": [{"type": "link", "text": "x", "url": "file:///private"}]},
                      {"type": "paragraph", "text": "x" * 32769},
                      {"type": "table", "rows": [["a"], ["a", "b"]]},
                      {"type": "table", "rows": [["a"] * 21]},
                      {"type": "photo", "path": "PRIVATE"}):
            result = self.rich("--dry-run", body={"blocks": [block]}, code=1)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
            self.assertNotIn("PRIVATE", str(result))
        self.assertFalse((self.home / "writes").exists())

    def test_no_matching_update_is_unknown(self):
        plan = self.rich("--dry-run")["data"]["plan_id"]
        self.approve(plan)
        (self.home / "other-update").touch()
        result = self.rich("--execute", plan, code=1)
        self.assertEqual(result["data"]["status"], "outcome_unknown")
        self.assertNotIn("message_id", result["data"])
        self.assertFalse((self.home / "rich-read").exists())
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["native"])

    def test_boundaries_and_untrusted_json(self):
        from pyrogram.raw import types as r
        from tgharness.operations import rich_send
        from tgharness.core.errors import HarnessError
        with self.assertRaises(ValueError):
            rich_send.parse(b'{"blocks":[],"blocks":[]}')
        with self.assertRaises(ValueError):
            rich_send.parse(b" " * rich_send.MAX_BYTES + b"{}")
        def make(text):
            return {"type": "paragraph", "text": text}
        text = "👋" * 32768
        result = rich_send.build({"blocks": [make(text)]}, r)
        self.assertEqual(result.blocks[0].text.text, text)
        with self.assertRaises(HarnessError):
            rich_send.build({"blocks": [make(text), make("x")]}, r)
        with self.assertRaises(HarnessError):
            rich_send.build({"blocks": [make("x")] * 501}, r)
        with self.assertRaises(HarnessError):
            rich_send.build({"blocks": [make("   ")]}, r)