"""Bounded Telegram reads and projection work with synthetic peers."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from support.fake_telegram import native_message, rich_message
from tgharness.core import history, refs, views
from tgharness.operations import context


class ReadReuse(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = rich_message(42).chat
        self.app = NS(get_chat=AsyncMock(return_value=self.chat), get_me=AsyncMock(return_value=NS(id=202)))

    async def test_detail_version_uses_unmodified_projection_once(self):
        from pyrogram.raw.types import MessageReplyHeader, PeerUser
        msg = await native_message(header=MessageReplyHeader(reply_to_msg_id=5, reply_to_peer_id=PeerUser(user_id=1)))
        msg.chat = self.chat
        msg.reply_to_message_id = 5
        self.app.get_messages = AsyncMock(return_value=msg)

        async def stream(*args, **kwargs):
            yield msg

        self.app.get_chat_history = stream
        expected = views.observed_version(msg, 202)
        for view in ("brief", "auto", "detail"):
            opts = dict(view=view, with_version=True)
            with patch.object(views, "add_rich", wraps=views.add_rich) as rich:
                rows, _ = await history.history_page(self.app, dict(chat_id=self.chat.id, **opts), "work")
                item, _ = await refs.inspect_message(self.app, "inspect", dict(chat_id=self.chat.id, message_id=60,
                                                                             **opts), "work")
                data, _ = await context.message_context(self.app, "https://t.me/example/60", parents=0,
                                                        around=0, bundle=True, **opts)
                self.assertNotIn("reply_to", data["target"])
                for row in (*rows, item, data["target"]):
                    self.assertEqual(row["target_version"], expected)
                if view == "detail":
                    self.assertEqual(rich.call_count, 3)

    async def test_scoped_batch_resolves_username_once(self):
        from tgharness.core import batch, mcp_scope
        from tgharness.core.errors import HarnessError
        self.app.get_messages = AsyncMock(return_value=rich_message(42))
        for op in ("chat", "profile", "inspect", "media_info"):
            with self.subTest(op=op):
                args = {} if op in ("chat", "profile") else dict(message_id=42)
                results = []
                for ref in (str(self.chat.id), "@example"):
                    self.app.get_chat.reset_mock()
                    req = batch.prepare(dict(id="one", op=op, args=dict(chat_id=ref, **args)),
                                        ["*"], mcp_scope.READS, cli=True)
                    results.append(await mcp_scope.scoped_read(self.app, req, "work"))
                    self.app.get_chat.assert_awaited_once_with(req["inputs"]["chat_id"], force_full=False)
                self.assertEqual(*results)
                self.app.get_messages.reset_mock()
                with self.assertRaises(HarnessError) as exc:
                    await mcp_scope.scoped_read(self.app, dict(req, allowed=["@example"]), "work")
                self.assertEqual(exc.exception.code, "ACCESS_DENIED")
                self.app.get_messages.assert_not_awaited()

    async def test_bundle_reuses_both_parents_without_losing_sequence(self):
        def one(mid):
            msg = rich_message(mid)
            msg.media_group_id = None
            msg.message_thread_id = None
            return msg

        async def fetch(chat, message_ids, replies):
            calls.append(message_ids)
            if isinstance(message_ids, list):
                return [one(i) for i in reversed(message_ids)]
            return one(message_ids)

        calls = []
        self.app.get_messages = fetch
        data, _ = await context.message_context(self.app, "https://t.me/example/42", bundle=True)
        self.assertEqual(calls, [42, 41, 40, [43, 44]])
        self.assertEqual([m["id"] for m in data["parents"]], ["41", "40"])
        self.assertEqual(data["before"], [])
        self.assertEqual(data["sequence_ids"], ["40", "41", "42", "43", "44"])

    async def test_history_sdk_empty_lookahead_and_empty_page_resume(self):
        from io import BytesIO
        from pyrogram import Client, raw, types
        from pyrogram.raw.core import TLObject
        from tgharness.core.errors import HarnessError
        r = raw.types
        app = Client("offline", in_memory=True)
        app.me = types.User(id=202, first_name="Me")
        app.storage.user_id = AsyncMock(return_value=202)
        app.resolve_peer = AsyncMock(return_value=r.InputPeerChat(chat_id=1))
        app.fetch_peers = AsyncMock(return_value=False)

        def page(ids, other=False):
            messages = [r.Message(message="Hi", from_id=r.PeerUser(user_id=83), peer_id=r.PeerChat(chat_id=1),
                                  date=1700000000, id=i) if i > 42 or i == 37 else r.MessageEmpty(id=i)
                        for i in ids]
            if other:
                messages[-1].peer_id = r.PeerChat(chat_id=2)
            wire = r.messages.Messages(messages=messages, topics=[], users=[r.User(id=83, first_name="A")],
                                       chats=[r.ChatEmpty(id=1), r.ChatEmpty(id=2)])
            return TLObject.read(BytesIO(wire.write()))

        async def invoke(query, **kw):
            start = (query.offset_id or 46) - 1
            return page(range(start, max(36, start - query.limit), -1))

        app.invoke = invoke
        args = dict(chat_id=-1, limit=3, view="brief", _strict_chat=True)
        rows, meta = await history.history_page(app, args, "work")
        self.assertEqual([m["id"] for m in rows], ["45", "44", "43"])
        self.assertTrue(meta["has_more"] and meta["partial"])
        cursor = meta["next_cursor"]
        rows, meta = await history.history_page(app, dict(args, cursor=cursor), "work")
        self.assertEqual(rows, [])
        self.assertTrue(meta["has_more"] and meta["next_cursor"] != cursor)
        rows, meta = await history.history_page(app, dict(args, cursor=meta["next_cursor"]), "work")
        self.assertEqual([m["id"] for m in rows], ["37"])
        self.assertFalse(meta["has_more"])
        app.invoke = AsyncMock(return_value=page([45, 44, 43, 42], other=True))
        with self.assertRaises(HarnessError) as exc:
            await history.history_page(app, args, "work")
        self.assertEqual(exc.exception.code, "TARGET_MISMATCH")

    async def test_history_checks_first_peer_even_without_refs(self):
        from tgharness.core.errors import HarnessError

        async def stream(chat, **opts):
            yield rich_message(42)

        self.app.get_chat_history = stream
        for view in (None, "brief", "detail"):
            with self.subTest(view=view):
                with self.assertRaises(HarnessError) as exc:
                    await history.history_page(self.app, dict(chat_id=-77, view=view), "work")
                self.assertEqual(exc.exception.code, "TARGET_MISMATCH")
                rows, _ = await history.history_page(self.app, dict(chat_id=self.chat.id, view=view), "work")
                self.assertEqual(len(rows), 1)

    async def test_history_empty_at_tail_split_keeps_numeric_peer(self):
        async def stream(peer, *, limit, **opts):
            if limit == 100:
                for mid in range(200, 101, -1):
                    yield NS(id=mid, chat=self.chat)
                yield NS(id=101, empty=True, chat=None)
            else:
                self.assertEqual((peer, opts["max_id"]), (self.chat.id, 101))
                yield NS(id=100, chat=self.chat)

        self.app.get_chat_history = stream
        rows, meta = await history.history_page(self.app, dict(chat_id="@example", limit=100), "work")
        self.assertEqual([msg.id for msg in rows], [*range(200, 101, -1), 100])
        self.assertTrue(meta["has_more"] and meta["next_cursor"])
