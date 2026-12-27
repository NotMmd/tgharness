from types import SimpleNamespace

from pyrogram.raw import types as r
from tgharness.core.views import BRIEF, DETAIL, project

from .base import OfflineCase


class RichTests(OfflineCase):
    def test_wire_and_cli(self):
        self.configure()
        cmd = ("history", "@rich")
        brief = self.invoke("--view", "brief", *cmd)["data"][0]
        self.assertEqual(brief["text"], "برنامه\n📚 جزئیات\nامروز\nریاضی\t۱۰\nبیشتر\nتمرین")
        self.assertTrue(brief["is_rich"])
        self.assertNotIn("rich_message", brief)
        self.start_server()
        result = self.invoke("--view", "detail", *cmd)
        self.assertEqual(result["meta"]["transport"], "ipc")
        detail = result["data"][0]
        self.assertEqual(detail["text"], brief["text"])
        body = detail["rich_message"]
        self.assertTrue(body["rtl"])
        self.assertNotIn("photos", body)
        title, para, table, fold = body["blocks"]
        self.assertEqual(title["text"]["type"], "TextBold")
        self.assertEqual(para["text"]["texts"][0]["document_id"], "9007199254740993")
        self.assertEqual(para["text"]["texts"][2]["url"], "https://example.org/")
        self.assertTrue(table["rows"][0]["cells"][0]["header"])
        self.assertEqual(fold["blocks"][0]["text"]["type"], "TextSpoiler")
        legacy = self.invoke(*cmd)["data"][0]
        self.assertEqual(legacy["rich_message"], body)
        self.assertEqual(legacy["text"], brief["text"])

        context = self.invoke("--view", "detail", "context", "https://t.me/example/60",
                              "--parents", "0", "--around", "0")
        self.assertEqual(context["data"]["target"]["rich_message"], body)

    def test_classic_text_link_and_custom_emoji(self):
        from pyrogram import enums, types
        msg = types.Message(id=9, text="📚 متن", entities=[
            types.MessageEntity(type=enums.MessageEntityType.TEXT_LINK, offset=3, length=3,
                                url="https://example.org/"),
            types.MessageEntity(type=enums.MessageEntityType.CUSTOM_EMOJI, offset=0, length=2,
                                custom_emoji_id=9007199254740993)])
        self.assertEqual(project(msg, BRIEF)["text"], msg.text)
        link, emoji = project(msg, DETAIL)["entities"]
        self.assertEqual((link["offset"], link["url"]), (3, "https://example.org/"))
        self.assertEqual(emoji["custom_emoji_id"], "9007199254740993")

    def test_mixed_and_unsupported(self):
        body = r.RichMessage(blocks=[r.PageBlockMath(source="x"), r.PageBlockUnsupported()],
                             photos=[], documents=[])
        msg = SimpleNamespace(id=2, text="fallback", _raw=SimpleNamespace(rich_message=body))
        row = project(msg, DETAIL)
        self.assertEqual(row["text"], "fallback")
        self.assertEqual(row["rich_text"], "x")
        self.assertTrue(row["rich_partial"])
        self.assertEqual(project(msg, {"id"}), {"id": "2"})
        body.blocks.pop()
        body.part = True
        self.assertTrue(project(msg, BRIEF)["rich_partial"])
        body.part = False
        for _ in range(50):
            body.blocks = [r.PageBlockDetails(title=r.TextEmpty(), blocks=body.blocks)]
        self.assertTrue(project(msg, BRIEF)["rich_partial"])

    def test_bundle_native_rich(self):
        self.configure()
        args = ("context", "https://t.me/example/60", "--parents", "0", "--around", "0")
        plain = self.invoke("--view", "detail", *args)["data"]["target"]
        detailed = self.invoke("--view", "detail", *args, "--bundle")["data"]["target"]
        self.assertEqual(detailed, plain)
        self.assertTrue(detailed["rich_message"]["rtl"])
        self.assertEqual(self.invoke(*args, "--bundle")["data"]["target"]["text"], plain["text"])

    def test_bundle_quote_through_fork_parser(self):
        import asyncio
        from support.fake_telegram import native_message
        from tgharness.operations.context import _bundle_row
        header = r.MessageReplyHeader(reply_to_msg_id=2, quote=True, quote_text="👋 سلام", quote_offset=0,
                                      quote_entities=[r.MessageEntityBold(offset=3, length=4)])
        msg = asyncio.run(native_message(header=header))
        quote = _bundle_row(msg, DETAIL)["quote"]
        self.assertEqual(quote["text"], "👋 سلام")
        self.assertEqual(quote["position_utf16"], 0)
        self.assertEqual(quote["entities"], [{"offset": 3, "length": 4, "type": "bold"}])
        self.assertNotIn("entities", _bundle_row(msg, BRIEF)["quote"])
