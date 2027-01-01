"""Sender, count and completion behavior through the real message parser."""
import unittest
from io import BytesIO
from unittest.mock import AsyncMock

from pyrogram import Client, enums, raw, types
from pyrogram.raw.core import TLObject

from tgharness.operations import saved, search, threads


class SliceCompletion(unittest.IsolatedAsyncioTestCase):
    async def read(self, mode, case, **extra):
        r = raw.types
        app = Client("offline", in_memory=True, fetch_replies=0)
        app.me = types.User(id=202, first_name="Self")
        app.get_me = AsyncMock(return_value=app.me)
        app.get_chat = AsyncMock(return_value=types.Chat(id=-1, type=enums.ChatType.GROUP))
        app.get_messages = AsyncMock(return_value=types.Message(id=5, chat=app.get_chat.return_value))
        own = mode == "saved"
        app.resolve_peer = AsyncMock(return_value=r.InputPeerSelf() if own else r.InputPeerChat(chat_id=1))
        peer = r.PeerUser(user_id=202) if own else r.PeerChat(chat_id=1)
        chat = r.Chat(id=1, title="demo", photo=r.ChatPhotoEmpty(), participants_count=2, date=1, version=2)
        calls = []

        async def invoke(q, **kwargs):
            calls.append(q)
            if case == "short":
                ids = [12, 11, 10, 9, 8][q.add_offset:][:min(2, q.limit)]
            else:
                ids = [12, 11] if len(calls) == 1 else []
            messages = [r.Message(id=i, peer_id=peer, date=1700000000, message="hello", out=True,
                                  from_id=r.PeerUser(user_id=202)) for i in ids]
            data = dict(messages=messages, topics=[], users=[r.User(id=202, first_name="Self", is_self=True)],
                        chats=[chat])
            if case == "complete":
                result = r.messages.Messages(**data)
            else:
                total = {"gap": 4, "short": 5}.get(case, 2)
                result = r.messages.MessagesSlice(count=total, inexact=case == "inexact", **data)
            return TLObject.read(BytesIO(result.write()))

        app.invoke = invoke
        args = {"search": dict(chat_id=-1, query="hello"), "saved": dict(query="hello"),
                "replies": dict(chat_id=-1, message_id=5), "search_global": dict(scope="main", query="hello")}[mode]
        handler = {"saved": saved.saved, "replies": threads.browse_thread}.get(mode, search.search_messages)
        rows, meta = await handler(app, mode, dict(args, **extra), "work")
        return [int(row["id"]) for row in rows], meta, calls

    async def test_inexact_is_not_a_complete_result(self):
        for mode in ("saved", "search", "replies", "search_global"):
            with self.subTest(mode=mode):
                ids, meta, _ = await self.read(mode, "inexact")
                self.assertEqual(ids, [12, 11])
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["has_more"])
                self.assertTrue(meta["warning"])

    async def test_empty_tail_before_reported_count(self):
        for mode in ("search", "saved", "replies", "search_global"):
            with self.subTest(mode=mode):
                ids, meta, calls = await self.read(mode, "gap")
                self.assertEqual((ids, len(calls)), ([12, 11], 2))
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["has_more"])

    async def test_topic_count_gap(self):
        from support.fake_telegram import OfflineClient
        app = OfflineClient(name="offline")
        original = app.invoke

        async def invoke(q, **kwargs):
            page = await original(q, **kwargs)
            page.count = 4
            if q.offset_topic:
                page.topics = []
            return page

        app.invoke = invoke
        data, meta = await threads.browse_thread(app, "topics", {"chat_id": "@example"}, "work")
        self.assertEqual(len(data), 1)
        self.assertTrue(meta["partial"])
        self.assertIsNone(meta["has_more"])

    async def test_completed_page_needs_no_probe(self):
        for mode in ("search", "saved", "replies", "search_global"):
            for case in ("exact", "complete"):
                with self.subTest(mode=mode, case=case):
                    ids, meta, calls = await self.read(mode, case)
                    self.assertEqual(ids, [12, 11])
                    self.assertFalse(meta["partial"])
                    self.assertEqual(len(calls), 1)

    async def test_continue_short_slices_with_overlap(self):
        for mode in ("search", "saved", "replies"):
            with self.subTest(mode=mode):
                first, meta, _ = await self.read(mode, "short", limit=3)
                rest, end, calls = await self.read(mode, "short", limit=3, cursor=meta["next_cursor"])
                self.assertEqual(first + rest, [12, 11, 10, 9, 8])
                self.assertFalse(end["partial"])
                self.assertIs(end["has_more"], False)
                self.assertEqual([q.add_offset for q in calls], [2, 4])
