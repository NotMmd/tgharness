import unittest
from types import SimpleNamespace as NS

from tgharness.core.views import BRIEF, DETAIL, project


class Quality(unittest.TestCase):
    def test_recheck_notices_button_only_change(self):
        from tgharness.operations.recheck import snapshot
        msg = NS(id=1, reply_markup=NS(keyboard=[["تایید"]]))
        before = snapshot(msg, "sample")
        msg.reply_markup.keyboard = [["لغو"]]
        self.assertNotEqual(before["body"], snapshot(msg, "sample")["body"])
        msg.reply_markup.keyboard = [["x" * 130]]
        self.assertIsNone(snapshot(msg, "sample")["body"])

    def test_rich_hints_and_quote(self):
        from pyrogram.raw import types as r
        rich = r.RichMessage(blocks=[r.PageBlockParagraph(text=r.TextUrl(
            text=r.TextCustomEmoji(document_id=123, alt="👋"), url="https://example.org", webpage_id=0))],
            photos=[], documents=[])
        msg = NS(id=1, _raw=NS(rich_message=rich), quote=NS(text="دیروز"))
        self.assertEqual(project(msg, BRIEF)["more"], ["custom_emoji", "hidden_link", "quote"])
        self.assertEqual(project(msg, DETAIL)["quote"]["text"], "دیروز")

    def test_bounded_keyboard(self):
        msg = NS(id=1, reply_markup=NS(keyboard=[["سلام", "x" * 130] + ["a"] * 64]))
        row = project(msg, DETAIL)
        self.assertTrue(row["buttons_partial"])
        self.assertEqual(len(row["buttons"]), 64)
        self.assertEqual(row["buttons"][0]["label"], "سلام")
        self.assertEqual(len(row["buttons"][1]["label"]), 128)
        self.assertIn("buttons_partial", project(msg, BRIEF))

    def test_context_binds_menu_not_reaction_counts(self):
        from tgharness.core.views import review_context
        from tgharness.core.errors import HarnessError
        from pyrogram.raw import types as r
        b = r.KeyboardButtonCallback(text="ادامه", data=b"first")
        m = NS(id=1, _raw=NS(reply_markup=r.ReplyInlineMarkup(rows=[r.KeyboardButtonRow(buttons=[b])])))
        first = review_context(m)
        self.assertNotIn("first", str(first))
        m.reactions = NS(reactions=[NS(type=NS(emoji="👌"), count=1)])
        self.assertEqual(first, review_context(m))
        b.data = b"other"
        self.assertNotEqual(first, review_context(m))
        b.text = "A" * 130
        with self.assertRaises(HarnessError):
            review_context(m)
        with self.assertRaises(HarnessError):
            review_context(NS(id=2, _raw=NS(rich_message=r.RichMessage(blocks=[], part=True, photos=[], documents=[]))))

    def test_same_text_different_intent(self):
        from pyrogram import types, enums
        from datetime import datetime, timezone
        msg = NS(id=5, text="پرداخت 👋")
        self.assertNotIn("more", project(msg, BRIEF))
        msg.entities = [types.MessageEntity(type=enums.MessageEntityType.TEXT_LINK, offset=0,
                                           length=6, url="https://example.org/hidden"),
                        types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI, offset=7,
                                           length=2, custom_emoji_id="9007199254740993")]
        msg.edit_date = datetime.now(timezone.utc)
        brief = project(msg, BRIEF)
        self.assertEqual(set(brief.get("more", [])), {"edited", "hidden_link", "custom_emoji"})
        self.assertNotIn("example.org", str(brief))
        detail = project(msg, DETAIL)
        self.assertEqual(detail["entities"][0]["url"], msg.entities[0].url)
        self.assertEqual(detail["entities"][1]["custom_emoji_id"], "9007199254740993")
        self.assertEqual(project(msg, {"id"}), {"id": "5"})
