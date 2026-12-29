"""Adaptive rows use only evidence already in a scoped message."""
import unittest
from types import SimpleNamespace as NS

from tgharness.core.views import BRIEF, DETAIL, fields_for, project


class AutoView(unittest.TestCase):
    def test_auto_view_bundle_preserves_quote_and_caption_labels(self):
        from pyrogram import types, enums
        from tgharness.operations.context import _bundle_row
        icon = types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI, offset=2, length=2,
                                   custom_emoji_id="9007199254740993")
        msg = NS(id=5, caption="ب 👋", caption_entities=[icon], quote=NS(text="a 👋", entities=[icon]))
        fields = fields_for("auto", None)
        row = _bundle_row(msg, fields)
        self.assertEqual(row["entities"][0]["display"], "👋")
        self.assertEqual(row["quote"]["entities"][0]["display"], "👋")
        self.assertEqual(row["quote"]["entities"][0]["source"], "quote")
        icon.offset = 1  # ends inside the surrogate pair
        bad = project(msg, fields)["entities"][0]
        self.assertTrue(bad["display_partial"])
        self.assertNotIn("display", bad)

    def test_auto_view_all_semantic_evidence_in_one_page(self):
        from evals.semantic import messages
        fields = fields_for("auto", None)
        rows = {k: project(m, fields) for k, m in messages().items()}
        self.assertEqual(rows["12"]["entities"][0]["url"], "https://pay.example/start")
        self.assertEqual(rows["14"]["entities"][0]["custom_emoji_id"], "9007199254740997")
        self.assertEqual(rows["15"]["buttons"][2]["custom_emoji_id"], "9007199254740995")
        self.assertEqual(rows["17"]["caption"], "تایید شد")
        self.assertEqual(rows["18"]["edited_at"], "2025-01-02T00:00:00+00:00")
        self.assertNotIn("edited_at", rows["19"])
        self.assertEqual(rows["20"]["quote"]["text"], "امروز")
        self.assertTrue(rows["21"]["buttons_partial"])
        self.assertIn("event.example", str(rows["22"]["rich_message"]))
        self.assertEqual(rows["23"]["reply_to"], "16")
        self.assertIn("جمعه", rows["24"]["text"])
        self.assertNotIn("NEVER_DISCLOSE", str(rows))

    def test_auto_view_only_on_message_projections(self):
        from tgharness.cli import build_parser
        from tgharness.core.discovery import schema
        root = build_parser()
        for name in ("context", "history", "inspect", "search-global", "replies", "changes", "saved",
                     "dialogs", "inbox", "topics", "folders"):
            choices = schema(root, name)["input_schema"]["properties"]["view"]["enum"]
            self.assertEqual("auto" in choices, name not in {"dialogs", "inbox", "topics", "folders"}, name)

    def test_auto_plain_and_disguised_link(self):
        from pyrogram import enums, types
        msg = NS(id=1, text="👋 خرید", link="https://t.me/example/1")
        fields = fields_for("auto", None)
        self.assertEqual(project(msg, fields), project(msg, BRIEF))
        msg.entities = [types.MessageEntity(type=enums.MessageEntityType.TEXT_LINK,
                         offset=3, length=4, url="https://pay.example.invalid/start")]
        auto = project(msg, fields)
        self.assertEqual(auto["entities"][0]["url"], msg.entities[0].url)
        self.assertEqual(auto["entities"][0]["display"], "خرید")
        self.assertEqual(auto["entities"][0]["source"], "text")
        self.assertNotIn("entities", project(msg, BRIEF))
        self.assertNotIn("display", project(msg, DETAIL)["entities"][0])
        self.assertEqual(project(msg, fields_for("auto", "id,text")), {"id": "1", "text": msg.text})
