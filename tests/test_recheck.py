import unittest
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock, Mock

from tgharness.operations.recheck import compare, local_parent, snapshot, differences


class Recheck(unittest.IsolatedAsyncioTestCase):
    async def test_native_rich_text_filter(self):
        from pyrogram.raw import types as r
        from support.fake_telegram import native_message
        from tgharness.operations.changes import render
        from tgharness.operations.recheck import matches

        msg = await native_message()
        args = dict(kind="text", recheck=1)
        data, meta = render([msg], 202, msg.chat.id, args, 59, 60)
        self.assertEqual(([row["id"] for row in data], meta["through"]), (["60"], "60"))
        first = await compare(None, msg.chat.id, 202, "scope", {}, [msg], args)
        self.assertIn("60", first["window"])
        self.assertFalse(matches(msg, dict(kind="media")))
        msg._raw.rich_message.blocks = [r.PageBlockUnsupported()]
        self.assertFalse(matches(msg, args))
        self.assertFalse(matches(Obj(id=61, caption="caption"), args))

    async def test_unknown_counters_do_not_become_zero(self):
        from io import BytesIO
        from pyrogram import types as t, raw
        from pyrogram.raw.core import TLObject
        r = raw.types

        async def parse(total, minimal=False):
            msg = r.Message(id=41, peer_id=r.PeerUser(user_id=55), date=1735819200, message="text")
            if total is not None:
                msg.reactions = r.MessageReactions(min=minimal, results=[
                    r.ReactionCount(reaction=r.ReactionEmoji(emoticon="👍"), count=total)])
                msg.replies = r.MessageReplies(replies=total, replies_pts=1)
            msg = TLObject.read(BytesIO(msg.write()))
            user = TLObject.read(BytesIO(r.User(id=55, first_name="Test").write()))
            return await t.Message._parse(Mock(message_cache={}), msg, users={55: user},
                                          chats={}, replies=0)

        args = dict(recheck=5)
        app = Obj(get_messages=AsyncMock())
        first = await compare(app, 55, 99, "scope", {}, [await parse(2)], args)
        app.get_messages.return_value = [await parse(None)]
        missing = await compare(app, 55, 99, "scope", first, [], args)
        self.assertEqual(missing["updates"], [])
        self.assertTrue(missing["partial"])
        self.assertEqual(missing["coverage"]["unknown"], {"reactions": ["41"], "replies": ["41"]})
        app.get_messages.return_value = [await parse(4, minimal=True)]
        partial = await compare(app, 55, 99, "scope", missing, [], args)
        self.assertEqual([e["type"] for e in partial["updates"]], ["replies_changed"])
        self.assertTrue(partial["partial"])
        app.get_messages.return_value = [await parse(4)]
        full = await compare(app, 55, 99, "scope", partial, [], args)
        event, = full["updates"]
        self.assertEqual((event["type"], event["before"], event["after"]), ("reactions_changed", 2, 4))
        self.assertEqual(full["coverage"]["gap"], ["41"])

    def test_reordering_reactions_or_changing_sender_is_not_an_edit(self):
        from pyrogram import types as t
        reactions = [t.Reaction(type=t.ReactionTypeEmoji(emoji=e), count=1) for e in ("👍", "👌")]
        msg = t.Message(id=3, text="content", reactions=t.MessageReactions(reactions=reactions))
        before = snapshot(msg, "sample")
        reactions.reverse()
        msg.from_user = t.User(id=83, first_name="test")
        self.assertEqual(list(differences(before, snapshot(msg, "sample"), "ref")), [])

    def test_no_cross_chat_or_topic_header_inference(self):
        msg = Obj(reply_to_message_id=7, is_topic_message=True, message_thread_id=7)
        self.assertIsNone(local_parent(msg))
        msg.reply_to_message_id = 8
        self.assertEqual(local_parent(msg), "8")
        msg._raw = Obj(reply_to=Obj(reply_to_peer_id=Obj(channel_id=1)))
        self.assertIsNone(local_parent(msg))
