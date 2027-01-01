"""Pagination and dispatch against the installed fork with synthetic RPCs."""
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from tgharness.core import limits, views
from tgharness.core.errors import HarnessError
from tgharness.operations import changes, context, reactions, saved, search, threads


class ReadBoundaries(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.chat = NS(id=-1001234567890, type=NS(name="SUPERGROUP"), available_reactions=None)
        self.app = NS(get_me=AsyncMock(return_value=NS(id=202)), get_chat=AsyncMock(return_value=self.chat),
                      get_messages=AsyncMock(return_value=NS(id=100, chat=self.chat, empty=False)))

    async def test_invalid_input_before_admission_or_reads(self):
        for op, args, handler in (("thread", dict(topic_id=0), threads.browse_thread),
                                  ("replies", dict(message_id=-1), threads.browse_thread),
                                  ("search", dict(query="hi", topic=2**31), search.search_messages),
                                  ("saved", dict(message_id=0), saved.saved),
                                  ("saved", dict(ref="bad"), saved.saved)):
            if op != "saved":
                args["chat_id"] = self.chat.id
            with self.subTest(op=op, args=args):
                with self.assertRaises(HarnessError):
                    limits.cost(op, args)
                with self.assertRaises(HarnessError):
                    await handler(self.app, op, args, "work")
                self.app.get_me.assert_not_awaited()
                self.app.get_chat.assert_not_awaited()

    async def test_reaction_ref_reuses_bound_identity_and_full_chat(self):
        await reactions.inspect_reactions(self.app, "reactions", dict(ref=f"m1:202:{self.chat.id}:100"), "work")
        self.app.get_chat.assert_awaited_once_with(self.chat.id, force_full=True)
        self.app.get_me.assert_awaited_once()
        with self.assertRaises(HarnessError) as cm:
            await reactions.inspect_reactions(self.app, "reactions", dict(ref=f"m1:303:{self.chat.id}:100"), "work")
        self.assertEqual(cm.exception.code, "REF_ACCOUNT_MISMATCH")
        self.app.get_chat.assert_awaited_once()

    async def test_reaction_link_reads_full_chat_once(self):
        args = dict(ref="https://t.me/example/100")
        await reactions.inspect_reactions(self.app, "reactions", args, "work")
        self.app.get_chat.assert_awaited_once()
        self.assertTrue(self.app.get_chat.await_args.kwargs["force_full"])
        self.app.get_me.assert_awaited_once()

    async def test_project_once(self):
        async def stream(*args, **kwargs):
            yield NS(chat=self.chat, id=8, text="match")
        self.app.search_messages = self.app.get_chat_history = stream
        for opts in (dict(local=True), dict(explain=True)):
            with patch.object(views, "add_rich", wraps=views.add_rich) as rich:
                args = dict(chat_id=self.chat.id, query="match", view="brief", **opts)
                rows, _ = await search.search_messages(self.app, "search", args, "work")
                self.assertEqual(rows[0]["match"]["kind"], "literal")
                self.assertEqual(rich.call_count, 1)

    async def test_dialog_lookahead_without_a_top_message(self):
        from pyrogram import Client, raw
        from tgharness.operations.dialogs import list_dialogs
        r = raw.types
        users = [r.User(id=i, first_name="A") for i in (5, 6, 7)]
        dialogs = [r.Dialog(peer=r.PeerUser(user_id=u.id), top_message=42, read_inbox_max_id=0,
                            read_outbox_max_id=0, unread_count=1, unread_mentions_count=0,
                            unread_reactions_count=0, unread_poll_votes_count=0,
                            notify_settings=r.PeerNotifySettings()) for u in users]
        self.app.get_dialogs = Client.get_dialogs.__get__(self.app)
        self.app.get_dialogs_count = AsyncMock(return_value=10)
        from io import BytesIO
        from pyrogram.raw.core import TLObject
        result = r.messages.DialogsSlice(count=10, dialogs=dialogs, users=users, messages=[], chats=[])
        self.app.invoke = AsyncMock(return_value=TLObject.read(BytesIO(result.write())))
        rows, meta = await list_dialogs(self.app, "dialogs", dict(view="brief", limit=2), "work")
        self.assertEqual([d["id"] for d in rows], ["5", "6"])
        self.assertTrue(meta["has_more"])

    async def test_brief_dialog_anchor_without_message_parsing(self):
        from io import BytesIO
        from pyrogram import Client, raw, types
        from pyrogram.raw.core import TLObject
        from tgharness.operations.dialogs import list_dialogs
        r = raw.types
        self.app.get_dialogs = Client.get_dialogs.__get__(self.app)
        self.app.get_dialogs_count = AsyncMock(return_value=2)
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerUser(user_id=5, access_hash=1))
        self.app.message_cache = {}
        self.app.me = NS(id=202)
        calls = []

        async def invoke(q, **kw):
            calls.append((q.offset_id, q.offset_date, getattr(q.offset_peer, "user_id", None)))
            uid = 6 if q.offset_id else 5
            peer = r.PeerUser(user_id=uid)
            item = r.Dialog(peer=peer, top_message=42, read_inbox_max_id=0, read_outbox_max_id=0,
                            unread_count=int(uid == 6 or all_unread), pinned=uid == 5,
                            unread_mentions_count=0, unread_reactions_count=0,
                            unread_poll_votes_count=0, notify_settings=r.PeerNotifySettings())
            msg = r.Message(peer_id=peer, id=42, date=1700000000+uid, message="hello")
            result = r.messages.DialogsSlice(count=2, dialogs=[item], users=[r.User(id=uid, first_name="A")],
                                             messages=[msg], chats=[])
            return TLObject.read(BytesIO(result.write()))

        self.app.invoke = invoke
        all_unread = True
        for cmd in ("dialogs", "unread"):
            for view in ("brief", "detail"):
                calls.clear()
                with patch.object(types.Message, "_parse", wraps=types.Message._parse) as parse:
                    rows, meta = await list_dialogs(self.app, cmd, dict(view=view, limit=2), "work")
                self.assertEqual([row["id"] for row in rows], ["5", "6"])
                self.assertEqual([row["top_message_id"] for row in rows], ["42", "42"])
                self.assertEqual(calls, [(0, 0, None), (42, 1700000005, 5)])
                self.app.get_dialogs_count.assert_not_awaited()
                self.assertFalse(meta["partial"])
                self.assertEqual(parse.call_count, 2 if view == "detail" else 0)
                self.assertEqual("top_message" in rows[0], view == "detail")

        args = dict(view="detail", limit=1)
        for expected in ("5", "6"):
            with patch.object(types.Message, "_parse", wraps=types.Message._parse) as parse:
                rows, meta = await list_dialogs(self.app, "unread", args, "work")
                self.assertEqual(rows[0]["id"], expected)
                self.assertEqual(rows[0]["top_message"]["text"], "hello")
                self.assertEqual(parse.call_count, 1)
                args["cursor"] = meta["next_cursor"]

        all_unread = False
        for cmd, pinned, expected in (("unread", False, "6"), ("dialogs", True, "5")):
            with self.subTest(cmd=cmd), patch.object(types.Message, "_parse", wraps=types.Message._parse) as parse:
                args = dict(view="detail", limit=1, pinned_only=pinned)
                rows, meta = await list_dialogs(self.app, cmd, args, "work")
                self.assertEqual([row["id"] for row in rows], [expected])
                self.assertEqual(rows[0]["top_message"]["text"], "hello")
                self.assertEqual(meta["folders"]["main"], {"reported": 2, "scanned": 2})
                self.assertEqual(parse.call_count, 1)

    async def test_scheduled_exclusive_bounds_before_limit(self):
        from pyrogram import Client, raw, types
        from tgharness.core.history import history_page
        r = raw.types
        app = Client("offline", in_memory=True)
        app.me = types.User(id=202, first_name="Me")
        app.resolve_peer = AsyncMock(return_value=r.InputPeerSelf())
        peer = r.PeerUser(user_id=202)
        rows = [r.Message(id=i, date=1700000000, peer_id=peer, message="hi", from_id=peer, out=True)
                for i in range(5, 0, -1)]
        from io import BytesIO
        from pyrogram.raw.core import TLObject
        result = r.messages.Messages(messages=rows, chats=[], topics=[],
                                     users=[r.User(id=202, first_name="Me", is_self=True)])
        app.invoke = AsyncMock(return_value=TLObject.read(BytesIO(result.write())))
        args = dict(chat_id=202, is_scheduled=True, view="brief", min_id=1, max_id=5, limit=1)
        for reverse, expected in [(False, "4"), (True, "2")]:
            with self.subTest(reverse=reverse):
                data, meta = await history_page(app, dict(args, reverse=reverse), "work")
                self.assertEqual([i["id"] for i in data], [expected])
                self.assertIsNone(meta["next_cursor"])
                self.assertEqual(app.invoke.await_args.kwargs["sleep_threshold"], 0)
                self.assertEqual(app.invoke.await_args.kwargs["retries"], 0)
        app.invoke.reset_mock()
        for bad in (-1, 2**31, True):
            with self.assertRaises(HarnessError) as cm:
                await history_page(app, dict(args, max_id=bad), "work")
            self.assertEqual(cm.exception.code, "INVALID_ARGUMENT")
        app.invoke.assert_not_awaited()

    async def test_sparse_forward(self):
        from pyrogram import Client, raw, utils
        from tgharness.core.history import history_page
        ids = [109, 105, 103, 100, 99, 97]

        async def invoke(q, **kw):
            start = max(0, sum(i >= q.offset_id for i in ids) + q.add_offset)
            return [NS(id=i, chat=self.chat, text="hi") for i in ids[start:start + q.limit]
                    if i > q.min_id and (not q.max_id or i < q.max_id)]

        self.app.invoke = invoke
        self.app.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
        self.app.get_chat_history = Client.get_chat_history.__get__(self.app)
        with patch.object(utils, "parse_messages", AsyncMock(side_effect=lambda app, rows, **kw: rows)):
            args = dict(chat_id=self.chat.id, view="brief", limit=5, min_id=100, reverse=True)
            rows, meta = await history_page(self.app, args, "work")
            self.assertEqual([r["id"] for r in rows], ["103", "105", "109"])
            self.assertFalse(meta["has_more"])
            data, _ = await context.message_context(self.app, "https://t.me/example/100", parents=0, around=1)
            self.assertEqual([r["id"] for r in data["after"]], ["103"])
            rows = await changes.scan(self.app, self.chat.id, 3, after=100, through=109)
            self.assertEqual([r.id for r in rows], [103, 105, 109])

    async def test_short_forward_chunks_and_overlap(self):
        from pyrogram import Client, raw, utils
        from tgharness.core.history import history_page
        self.app.get_chat_history = Client.get_chat_history.__get__(self.app)
        self.app.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
        calls = []

        async def invoke(q, **kw):
            calls.append((q.min_id, q.limit))
            end = min(q.min_id + min(3, q.limit), 24)
            # At the end Telegram can clamp the window and repeat the boundary.
            ids = range(end, q.min_id, -1) if end > q.min_id else [24]
            return [NS(id=i, chat=self.chat, text="hi") for i in ids]

        self.app.invoke = invoke
        with patch.object(utils, "parse_messages", AsyncMock(side_effect=lambda app, rows, **kw: rows)):
            args = dict(chat_id=self.chat.id, view="brief", limit=5, min_id=10, reverse=True)
            data, meta = await history_page(self.app, args, "work")
            self.assertEqual([int(row["id"]) for row in data], list(range(11, 16)))
            self.assertTrue(meta["has_more"])
            self.assertEqual(calls, [(10, 6), (13, 3)])
            rows = await changes.scan(self.app, self.chat.id, 5, after=10, through=24)
            _, progress = changes.render(rows, 202, self.chat.id, args, 10, 24)
            self.assertEqual(progress["through"], "15")
            data, meta = await history_page(self.app, dict(args, min_id=23), "work")
            self.assertEqual([row["id"] for row in data], ["24"])
            self.assertFalse(meta["has_more"])

    async def test_global_deleted_tail_with_capped_slice(self):
        from pyrogram import raw, utils

        self.app.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
        calls = []

        async def invoke(q, **kw):
            # Each offset must use the rate returned for that exact boundary.
            if q.offset_id:
                self.assertEqual(q.offset_rate, 500 + q.offset_id)
            start = q.offset_id - 1 if q.offset_id else 105
            ids = list(range(start, max(0, start - min(q.limit, cap)), -1))
            calls.append((q.offset_id, q.limit))
            self.assertLess(len(calls), 12)
            rows = [NS(id=i, chat=self.chat, empty=False) if i != 106 - cap
                    else raw.types.MessageEmpty(id=i) for i in ids]
            return NS(messages=rows, count=105, next_rate=500 + ids[-1] if ids else None)

        async def parse(app, response, **kwargs):
            parsed.extend(row.id for row in response.messages if not isinstance(row, raw.types.MessageEmpty))
            return [NS(id=row.id, empty=True, chat=None) if isinstance(row, raw.types.MessageEmpty) else row
                    for row in response.messages]

        self.app.invoke = invoke
        with patch.object(utils, "parse_messages", parse):
            for cap in (4, 100):
                with self.subTest(cap=cap):
                    parsed = []
                    calls.clear()
                    args = dict(query="abc", scope="main", limit=cap)
                    rows, meta = await search.search_messages(self.app, "search_global", args, "work")
                    expected = [i for i in range(105, 0, -1) if i != 106 - cap]
                    self.assertEqual([int(row["id"]) for row in rows], expected[:cap])
                    self.assertTrue(meta["partial"])
                    self.assertTrue(meta["next_cursor"])
                    self.assertEqual(len(parsed), len(set(parsed)))

    async def test_global_rate_and_empty_tail(self):
        from pyrogram import Client, raw, utils
        self.app.search_global = Client.search_global.__get__(self.app)
        self.app.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
        calls = []
        async def invoke(q, **kw):
            calls.append((q.offset_id, q.offset_rate, q.limit))
            rows = [NS(id=i, chat=self.chat, date=None) for i in range(101, 1, -1)]
            if q.offset_id:
                rows = [NS(id=1, chat=self.chat, date=None)] if q.offset_rate == 73 else []
            elif empty:
                rows[-1] = NS(empty=True, chat=None, date=None)
            return NS(messages=rows, next_rate=73)
        self.app.invoke = invoke
        args = dict(query="abc", scope="main", limit=100)
        with patch.object(utils, "parse_messages", AsyncMock(side_effect=lambda app, r, **kw: r.messages)):
            for empty in (False, True):
                calls.clear()
                rows, meta = await search.search_messages(self.app, "search_global", args, "work")
                if empty:
                    self.assertTrue(meta["partial"])
                    self.assertGreaterEqual(len(rows), 99)
                else:
                    self.assertTrue(meta["has_more"])
                    self.assertEqual(calls[-1], (2, 73, 1))

    async def test_basic_roster_missing_lookahead_keeps_next_page(self):
        from pyrogram.raw import types as r
        from tgharness.operations.permissions import members
        self.chat.id, self.chat.type.name = -77, "GROUP"
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerChat(chat_id=77))
        ids = range(101, 113)
        group = r.ChatParticipants(chat_id=77, version=1, participants=[
            r.ChatParticipant(user_id=i, inviter_id=99, date=1) for i in ids])
        users = [r.User(id=i, first_name="A") if i != 104 else r.UserEmpty(id=i) for i in ids]
        self.app.invoke = AsyncMock(return_value=NS(full_chat=NS(id=77, participants=group), users=users))
        args = dict(chat_id=-77, limit=3)
        received = []
        for _ in range(4):
            rows, meta = await members(self.app, "members", args, "work")
            self.assertTrue(meta["partial"])
            received.extend(int(row["id"]) for row in rows)
            if not meta["next_cursor"]:
                break
            args["cursor"] = meta["next_cursor"]
        self.assertEqual(received, [i for i in ids if i != 104])
        self.assertIsNone(meta["next_cursor"])
        self.assertEqual(self.app.invoke.await_count, 4)

    async def test_sparse_roster_cost_is_bounded(self):
        from pyrogram import raw
        from tgharness.operations.permissions import members
        r = raw.types
        full = NS(id=1234567890, can_view_participants=True, participants_hidden=False, participants_count=1000)
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerChannel(channel_id=full.id, access_hash=1))
        calls = []

        async def invoke(q, **kw):
            if isinstance(q, raw.functions.channels.GetFullChannel):
                return NS(full_chat=full)
            calls.append(q.limit)
            chunk = range(q.offset+1, q.offset+q.limit+1)
            return r.channels.ChannelParticipants(count=1000, chats=[],
                participants=[r.ChannelParticipant(user_id=i, date=1) for i in chunk],
                users=[r.User(id=i, first_name="A") for i in chunk if i == 1000])

        self.app.invoke = invoke
        rows, meta = await members(self.app, "members", dict(chat_id=self.chat.id, limit=1), "work")
        self.assertEqual([row["id"] for row in rows], ["1000"])
        self.assertTrue(meta["partial"])
        self.assertEqual(sum(calls), 1000)
        self.assertEqual(calls[0], 2)
        self.assertLessEqual(max(calls), 200)
        self.assertLessEqual(len(calls), 12)

    async def test_member_short_slice_and_missing_user(self):
        from pyrogram import raw
        from tgharness.operations.permissions import members
        r = raw.types
        full = NS(id=1234567890, can_view_participants=True, participants_hidden=False, participants_count=12)
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerChannel(channel_id=full.id, access_hash=1))

        async def invoke(q, **kw):
            if isinstance(q, raw.functions.channels.GetFullChannel):
                return NS(full_chat=full)
            chunk = list(range(101, 113))[q.offset:][:min(cap, q.limit)]
            return r.channels.ChannelParticipants(count=12, chats=[],
                participants=[r.ChannelParticipant(user_id=i, date=1) for i in chunk],
                users=[r.User(id=i, first_name="A") for i in chunk if i != missing])

        self.app.invoke = invoke
        for cap, missing in ((3, None), (1, None), (20, 102), (20, 105), (1, 101), (3, 104)):
            with self.subTest(cap=cap, missing=missing):
                args = dict(chat_id=self.chat.id, limit=3)
                ids = []
                for _ in range(5):
                    rows, meta = await members(self.app, "members", args, "work")
                    ids.extend(int(row["id"]) for row in rows)
                    if not meta["next_cursor"]:
                        break
                    args["cursor"] = meta["next_cursor"]
                self.assertEqual(ids, [i for i in range(101, 113) if i != missing])

    async def test_member_offsets_and_legacy_prefix(self):
        from pyrogram import raw
        from tgharness.operations import permissions, pages
        r = raw.types
        calls = []
        ids = list(range(1, 1001))
        full = NS(id=1234567890, can_view_participants=True, participants_hidden=False)
        self.app.resolve_peer = AsyncMock(return_value=r.InputPeerChannel(channel_id=full.id, access_hash=1))
        self.app.storage = NS(user_id=AsyncMock(return_value=202))

        async def invoke(q, **kw):
            if isinstance(q, raw.functions.channels.GetFullChannel):
                return NS(full_chat=full)
            calls.append((q.offset, q.limit))
            chunk = ids[q.offset:q.offset+q.limit]
            return r.channels.ChannelParticipants(count=len(ids), chats=[],
                participants=[r.ChannelParticipant(user_id=i, date=1) for i in chunk],
                users=[r.User(id=i, first_name="A") for i in chunk])

        self.app.invoke = invoke
        args = dict(chat_id=self.chat.id, limit=100)

        async def read(cursor=None, account="work"):
            return await permissions.members(self.app, "members", dict(args, cursor=cursor), account)

        async def invalid(cursor, account="work"):
            with self.assertRaises(HarnessError) as cm:
                await read(cursor, account)
            self.assertEqual(cm.exception.code, "INVALID_CURSOR")

        received, cursor = [], None
        for i in range(10):
            data, meta = await read(cursor)
            self.assertFalse(meta["partial"])
            received.extend(int(row["id"]) for row in data)
            cursor = meta["next_cursor"]
            if i == 0:
                first = cursor
            if i == 8:
                last = cursor
        self.assertIsNone(cursor)
        self.assertEqual(received, ids)
        self.assertEqual(calls, [(0, 101)] + [(i-1, 102) for i in range(100, 900, 100)] + [(899, 101)])
        self.assertEqual(limits.cost("members", dict(args, cursor=last)), 3)
        ids.append(1001)
        _, capped = await read(last)
        self.assertTrue(capped["partial"])
        self.assertIsNone(capped["has_more"])
        self.assertIsNone(capped["next_cursor"])
        await invalid(first, "home")
        self.app.storage.user_id.return_value = 303
        await invalid(first)
        self.app.storage.user_id.return_value = 202
        legacy = pages._token(pages.page_scope("members", args, "work"), ids, 100)
        data, meta = await read(legacy)
        self.assertEqual(data[0]["id"], "101")
        self.assertTrue(meta["next_cursor"].startswith("p1."))
        ids[0], ids[1] = ids[1], ids[0]
        await invalid(legacy)
        # Offset cursors cannot detect edits before an unchanged boundary.
        self.assertEqual((await read(first))[0][0]["id"], "101")
        ids[99], ids[100] = ids[100], ids[99]
        await invalid(first)

    async def test_offset_reads(self):
        from pyrogram import Client, raw, utils
        limits_seen = []
        async def invoke(q, **kw):
            self.assertLess(len(limits_seen), 25)
            limits_seen.append(q.limit)
            chat = self.chat if isinstance(q, raw.functions.messages.GetReplies) else NS(id=202)
            start = 5000 - q.add_offset
            return NS(messages=[NS(id=i, chat=chat, empty=False) for i in range(start, start - q.limit, -1)])
        self.app.invoke = invoke
        self.app.resolve_peer = AsyncMock(return_value=raw.types.InputPeerSelf())
        for name in ("get_chat_history", "search_messages", "get_discussion_replies"):
            setattr(self.app, name, getattr(Client, name).__get__(self.app))
        with patch.object(utils, "parse_messages", AsyncMock(side_effect=lambda app, r, **kw: r.messages)):
            for op, method, args in [("saved", saved.saved, {}), ("saved", saved.saved, {"query": "abc"}),
                                     ("replies", threads.browse_thread, dict(chat_id=self.chat.id, message_id=100))]:
                args.update(limit=100, view="brief")
                limits_seen.clear()
                ids = []
                for _ in range(10):
                    rows, meta = await method(self.app, op, args, "work")
                    args["cursor"] = meta["next_cursor"]
                    ids.extend(int(row["id"]) for row in rows)
                self.assertEqual(ids, list(range(5000, 4000, -1)))
                self.assertEqual(sum(limits_seen), 1018)
