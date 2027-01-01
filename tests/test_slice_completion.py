"""Sender, count and completion behavior through the real message parser."""
import unittest
from io import BytesIO
from unittest.mock import AsyncMock

from pyrogram import Client, enums, raw, types
from pyrogram.raw.core import TLObject

from tgharness.core.errors import HarnessError
from tgharness.core.history import history_page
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
            if case in ("global_gap", "global_approx", "global_repeat_hit"):
                source = [12, 11, 10, 9, 8, 7]
                start = source.index(q.offset_id) + 1 if q.offset_id else 0
                ids = source[start:start + q.limit]
            elif case == "repeat":
                ids = [12, 11]
            elif case == "boundary":
                ids = [12, 11, 10, 9, 8, 7, 6][q.add_offset:][:q.limit]
            elif case == "overlap":
                ids = [12, 11, 10, 9, 8][max(0, q.add_offset-1):][:min(2, q.limit)]
            elif case in ("duplicate", "root"):
                ids = [12, 11, 5 if case == "root" else 11, 10, 9, 8][q.add_offset:][:min(2, q.limit)]
            elif case == "short":
                ids = [12, 11, 10, 9, 8][q.add_offset:][:min(2, q.limit)]
            else:
                ids = [12, 11] if len(calls) == 1 else []
            messages = [r.Message(id=i, peer_id=peer, date=1700000000, message="hello", out=True,
                                  from_id=r.PeerUser(user_id=202)) for i in ids]
            if case == "global_repeat_hit" and 10 in ids:
                messages[ids.index(10)].id = 11
            if case in ("global_gap", "global_approx"):
                messages = [r.MessageEmpty(id=m.id) if m.id in (10, 8) else m for m in messages]
            if case == "boundary" and 10 in ids:
                messages[ids.index(10)] = r.MessageEmpty(id=10)
            if case in ("hole", "foreign") and ids:
                messages[-1].id = 10
                other = r.PeerChat(chat_id=1) if case == "foreign" else None
                messages.insert(1, r.MessageEmpty(id=11, peer_id=other))
            data = dict(messages=messages, topics=[], users=[r.User(id=202, first_name="Self", is_self=True)],
                        chats=[chat])
            if case in ("complete", "hole", "foreign"):
                result = r.messages.Messages(**data)
            else:
                total = {"boundary": 7, "gap": 4, "short": 5, "repeat": 1000, "root": 5, "duplicate": 5, "overlap": 5}.get(case, 2)
                if case.startswith("global_"):
                    total = 6
                result = r.messages.MessagesSlice(count=total, inexact=case in ("inexact", "global_approx"), **data)
            return TLObject.read(BytesIO(result.write()))

        app.invoke = invoke
        if mode == "changes":
            from tgharness.operations.changes import changes
            args = dict(chat_id=-1, consumer="offline", backfill=7, **extra)
            rows, meta = await changes(app, mode, args, "work")
            return [int(row["id"]) for row in rows], meta, calls
        if mode == "history":
            app.storage.user_id = AsyncMock(return_value=202)
            rows, meta = await history_page(app, dict(chat_id=-1, view="brief", **extra), "work")
            return [int(row["id"]) for row in rows], meta, calls
        if mode == "local":
            mode, extra = "search", dict(local=True, **extra)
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

    async def test_global_gap_resumes_with_visible_hits(self):
        for limit in (1, 2, 3):
            with self.subTest(limit=limit):
                cursor, seen = None, []
                for _ in range(5):
                    ids, meta, calls = await self.read("search_global", "global_gap", cursor=cursor, limit=limit)
                    seen.extend(ids)
                    cursor = meta["next_cursor"]
                    if not cursor:
                        break
                self.assertEqual(seen, [12, 11, 9, 7])
                self.assertIsNone(cursor)
                self.assertTrue(meta["partial"])

    async def test_global_inexact_or_duplicate_lookahead(self):
        for case in ("global_approx", "global_repeat_hit"):
            with self.subTest(case=case):
                ids, meta, _ = await self.read("search_global", case, limit=2)
                self.assertEqual(ids, [12, 11])
                self.assertTrue(meta["partial"])
                self.assertTrue(meta["next_cursor"])
                ids, _, _ = await self.read("search_global", case, limit=2, cursor=meta["next_cursor"])
                self.assertEqual(ids, [9, 7 if case == "global_approx" else 8])

    async def test_global_stalled_anchor(self):
        ids, meta, calls = await self.read("search_global", "repeat", limit=99)
        self.assertEqual(ids, [12, 11])
        self.assertTrue(meta["partial"])
        self.assertIsNone(meta["has_more"])
        self.assertEqual(len(calls), 2)

    async def test_saved_skips_only_safe_placeholders(self):
        for query in (None, "hello"):
            with self.subTest(query=query):
                ids, meta, _ = await self.read("saved", "hole", query=query)
                self.assertEqual(ids, [12, 10])
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["has_more"])
                with self.assertRaises(HarnessError) as error:
                    await self.read("saved", "foreign", query=query)
                self.assertEqual(error.exception.code, "TARGET_MISMATCH")

    async def test_history_repeated_page_stops(self):
        for mode in ("history", "local"):
            with self.subTest(mode=mode):
                ids, meta, calls = await self.read(mode, "repeat", limit=9)
                self.assertEqual(ids, [12, 11])
                self.assertEqual([q.offset_id for q in calls], [0, 11])
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["has_more"])
                self.assertIsNone(meta["next_cursor"])

    async def test_history_incomplete_source(self):
        for case in ("gap", "inexact"):
            for mode, args in (("history", {}), ("local", {}), ("local", {"from_user": 202})):
                with self.subTest(case=case, mode=mode, args=args):
                    ids, meta, _ = await self.read(mode, case, **args)
                    self.assertEqual(ids, [12, 11])
                    self.assertTrue(meta.get("partial"))
                    self.assertIsNone(meta["has_more"])
                    self.assertTrue(meta["warning"])
                    if mode == "local":
                        self.assertTrue(meta["scan_incomplete"])

    async def test_history_complete_source(self):
        for case in ("complete", "exact"):
            for mode in ("history", "local"):
                with self.subTest(case=case, mode=mode):
                    ids, meta, calls = await self.read(mode, case)
                    self.assertEqual(ids, [12, 11])
                    self.assertEqual(len(calls), 1)
                    self.assertFalse(meta.get("partial"))
                    self.assertIs(meta["has_more"], False)

    async def test_incomplete_backfill_must_not_issue_cursor(self):
        for case in ("gap", "inexact", "repeat"):
            with self.subTest(case=case):
                with self.assertRaises(HarnessError) as exc:
                    await self.read("changes", case)
                self.assertEqual(exc.exception.code, "HISTORY_GAP")
        ids, meta, _ = await self.read("changes", "complete")
        self.assertEqual(ids, [11, 12])
        self.assertEqual(meta["through"], "12")

    async def test_reverse_history_completion(self):
        for case in ("gap", "inexact", "complete", "exact"):
            with self.subTest(case=case):
                ids, meta, calls = await self.read("history", case, reverse=True)
                self.assertEqual(ids, [11, 12])
                if case in ("gap", "inexact"):
                    self.assertTrue(meta.get("partial"))
                    self.assertIsNone(meta["has_more"])
                else:
                    self.assertEqual(len(calls), 1)
                    self.assertIs(meta["has_more"], False)

    async def test_offset_stream_stops_on_repeated_rows(self):
        for mode, options in (("saved", {}), ("saved", {"query": None}), ("search", {}), ("replies", {})):
            with self.subTest(mode=mode, options=options):
                ids, meta, calls = await self.read(mode, "repeat", limit=99, **options)
                self.assertEqual(ids, [12, 11])
                self.assertTrue(meta["partial"])
                self.assertIsNone(meta["next_cursor"])
                self.assertEqual([q.add_offset for q in calls], [0, 2])

    async def test_empty_lookahead_keeps_offset_cursor(self):
        for mode, options in (("saved", {}), ("saved", {"query": None}), ("search", {}), ("replies", {})):
            with self.subTest(mode=mode, options=options):
                ids, meta, _ = await self.read(mode, "boundary", limit=2, **options)
                self.assertTrue(meta["partial"])
                for start in (1, 4):
                    self.assertTrue(meta["next_cursor"])
                    rows, meta, calls = await self.read(mode, "boundary", cursor=meta["next_cursor"],
                                                       limit=2, **options)
                    self.assertEqual(calls[0].add_offset, start)
                    ids.extend(rows)
                self.assertEqual(ids, [12, 11, 9, 8, 7, 6])
                self.assertIsNone(meta["next_cursor"])

    async def test_non_message_lookahead_preserves_offset(self):
        for mode, case in (("search", "overlap"), ("replies", "overlap"), ("saved", "overlap"),
                           ("search", "duplicate"), ("saved", "duplicate"),
                           ("replies", "duplicate"), ("replies", "root")):
            with self.subTest(mode=mode, case=case):
                ids, meta, _ = await self.read(mode, case, limit=2)
                self.assertTrue(meta["partial"])
                for _ in range(2):
                    self.assertTrue(meta["next_cursor"])
                    rows, meta, _ = await self.read(mode, case, limit=2, cursor=meta["next_cursor"])
                    ids.extend(rows)
                self.assertEqual(ids, [12, 11, 10, 9, 8])
                self.assertIsNone(meta["next_cursor"])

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
