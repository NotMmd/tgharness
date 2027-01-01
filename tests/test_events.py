"""Subscription isolation and lifecycle without Telegram or a running daemon."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from tgharness.core.errors import HarnessError
from tgharness.core.events import EventHub, validate


class EventTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.app = SimpleNamespace(me=SimpleNamespace(id=202), add_handler=Mock(), remove_handler=Mock())
        self.hub = EventHub(self.app)
        self.addCleanup(self.hub.close)

    async def test_files_filter_skips_projection(self):
        from unittest.mock import patch
        from tgharness.core.events import Subscription
        sub = Subscription(73, {"files": True}, None)
        self.hub.watchers.add(sub)
        msg = SimpleNamespace(chat=SimpleNamespace(id=73, type=SimpleNamespace(name="PRIVATE")),
                              id=1, media=None, text="ignored")
        with patch("tgharness.core.events.project", return_value={}) as project:
            await self.hub._deliver(self.app, msg)
            project.assert_not_called()
            msg.media = SimpleNamespace(name="DOCUMENT")
            await self.hub._deliver(self.app, msg)
            self.assertEqual(sub.queue.qsize(), 1)
            project.assert_called_once()

    async def test_mentions_active_aliases_in_inbox_and_watch(self):
        from io import BytesIO
        from pyrogram import raw, types
        from pyrogram.raw.core import TLObject
        from tgharness.core.events import Subscription
        from tgharness.operations.inbox import _reasons
        r = raw.types
        user = r.User(id=202, first_name="Test", username="primary", usernames=[
            r.Username(username="primary", active=True, editable=True),
            r.Username(username="second", active=True), r.Username(username="former", active=False)])
        self.app.me = types.User._parse(self.app, TLObject.read(BytesIO(user.write())))
        for name, active in (("primary", True), ("SECOND", True), ("former", False)):
            with self.subTest(name=name):
                raw_msg = r.Message(id=42, peer_id=r.PeerChat(chat_id=1), from_id=r.PeerUser(user_id=83),
                                    date=1700000000, message="😀 @" + name,
                                    entities=[r.MessageEntityMention(offset=3, length=len(name) + 1)])
                msg = TLObject.read(BytesIO(raw_msg.write()))
                sub = Subscription(-1, {"mentions": True}, 1)
                self.hub.watchers = {sub}
                chat = SimpleNamespace(id=-1, type=SimpleNamespace(name="GROUP"))
                await self.hub._deliver(self.app, SimpleNamespace(id=42, chat=chat, _raw=msg, text=msg.message))
                reason = _reasons(msg, -1, self.app.me, {}, set()).get("mention")
                self.assertEqual((reason, sub.queue.qsize()), ("entity.username", 1) if active else (None, 0))

    def test_mentions_encode_once(self):
        from pyrogram.raw.types import MessageEntityMention
        from tgharness.operations.inbox import _mention
        body = Mock(wraps="🌱 @one @two")
        raw = SimpleNamespace(message=body, entities=[MessageEntityMention(offset=i, length=4) for i in (3, 8)])
        self.assertEqual(_mention(raw, SimpleNamespace(username="two")), "entity.username")
        body.encode.assert_called_once_with("utf-16-le")

    async def test_shared_handler_cancel_delivery_and_stop(self):
        a, b, c = [asyncio.create_task(self.hub.wait(chat, 30)) for chat in (73, 73, 74)]
        await asyncio.sleep(0)
        self.app.add_handler.assert_called_once()
        handler, group = self.app.add_handler.call_args.args
        a.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await a
        self.app.remove_handler.assert_not_called()
        msg = SimpleNamespace(id=7, chat=SimpleNamespace(id=73), text="hello", outgoing=True)
        await handler.callback(object(), msg)
        for key in ("business_connection_id", "guest_query_id", "service", "scheduled", "empty"):
            await handler.callback(self.app, SimpleNamespace(**vars(msg), **{key: True}))
        self.assertFalse(any(f.done() for f in self.hub.listeners))
        await handler.callback(self.app, msg)
        result = await asyncio.wait_for(b, 1)
        self.assertTrue(result["message"]["outgoing"])
        self.assertEqual(result["message"]["ref"], "m1:202:73:7")
        self.assertFalse(c.done())
        self.hub.close()
        with self.assertRaises(HarnessError) as error:
            await asyncio.wait_for(c, 1)
        self.assertEqual(error.exception.code, "EVENTS_UNAVAILABLE")
        self.assertFalse(self.hub.listeners)
        self.app.remove_handler.assert_called_once_with(handler, group)

    async def test_bounded_subscriptions(self):
        tasks = [asyncio.create_task(self.hub.wait(i, 30)) for i in range(1, 33)]
        await asyncio.sleep(0)
        try:
            with self.assertRaises(HarnessError) as error:
                await asyncio.wait_for(self.hub.wait(73, 30), 1)
            self.assertEqual(error.exception.code, "BUSY")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertFalse(self.hub.listeners)
        self.app.remove_handler.assert_called_once()

    def test_validate_grants_and_bounds(self):
        self.assertEqual(validate({"chat_id": 73}), 30)
        for args in ({"chat_id": False}, {"chat_id": 0}, {"timeout": True}, {"timeout": 1.0},
                     {"history": True}, {"chat_id": "https://t.me/example/4"}):
            with self.assertRaises(HarnessError):
                validate({"chat_id": 73, **args})
        with self.assertRaises(HarnessError) as error:
            validate({"chat_id": 73, "_allowed": ["74"]})
        self.assertEqual(error.exception.code, "ACCESS_DENIED")

    async def test_burst_respects_one_shot_and_reports_stream_overflow(self):
        from pyrogram.raw import types as r
        from unittest.mock import AsyncMock
        chat = -1001234567890
        single = asyncio.create_task(self.hub.watch(chat, {"deletes": True}, 3, None))
        emit = AsyncMock()
        multiple = asyncio.create_task(self.hub.watch(chat, {"deletes": True, "limit": 2}, 3, emit))
        continuous = asyncio.create_task(self.hub.watch(chat, {"deletes": True}, 3, AsyncMock()))
        await asyncio.sleep(0)
        batch = r.UpdateDeleteChannelMessages(channel_id=1234567890, messages=list(range(1, 50)), pts=1, pts_count=49)
        await self.hub._raw(self.app, batch, {}, {})
        first, second, gap = await asyncio.gather(single, multiple, continuous, return_exceptions=True)
        self.assertIsInstance(gap, HarnessError)
        self.assertEqual(gap.code, "EVENT_GAP")
        self.assertIsInstance(first, dict, str(first))
        self.assertIsInstance(second, dict, str(second))
        self.assertEqual(first["message_id"], "1")
        self.assertEqual(second["message_id"], "2")
        emit.assert_awaited_once_with(first)
        self.assertFalse(self.hub.watchers)
        self.app.add_handler.assert_called_once()  # Only raw updates, shared by all three.
        self.app.remove_handler.assert_called_once()

    async def test_mixed_wait_watch_close(self):
        from unittest.mock import AsyncMock
        a = asyncio.create_task(self.hub.wait(73, 30))
        b = asyncio.create_task(self.hub.watch(73, {"edits": True, "reactions": True}, None, AsyncMock()))
        await asyncio.sleep(0)
        a.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await a
        self.assertTrue(self.hub.watchers)
        self.hub.close()
        with self.assertRaises(HarnessError) as error:
            await asyncio.wait_for(b, 1)
        self.assertEqual(error.exception.code, "EVENTS_UNAVAILABLE")
        self.assertFalse(self.hub.watchers)
        self.assertEqual(self.app.add_handler.call_count, self.app.remove_handler.call_count)

    async def test_idle_window_capacity_concurrent_disconnect_and_expiry(self):
        from unittest.mock import patch
        from tgharness.core import event_replay as replay
        args = {"consumer": "one"}
        with patch.object(replay, "IDLE_SECONDS", 0.05):
            start = await self.hub.watch(73, args, 0.001, None)
            offset = start["_watch_meta"]["next_cursor"]
            tasks = [asyncio.create_task(self.hub.watch(73, {"consumer": str(i)}, 30, None))
                     for i in range(replay.MAX_STREAMS - 1)]
            await asyncio.sleep(0)
            with self.assertRaises(HarnessError) as full:
                await self.hub.watch(73, {"consumer": "ninth"}, 1, None)
            self.assertEqual(full.exception.code, "BUSY")
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            self.assertTrue(all(isinstance(x, asyncio.CancelledError) for x in results))
            await asyncio.sleep(0.1)
            self.assertFalse(self.hub.streams or self.hub.watchers or self.hub.handlers)
            with self.assertRaises(HarnessError) as expired:
                await self.hub.watch(73, dict(args, cursor=offset), 1, None)
            self.assertEqual(expired.exception.code, "EVENT_GAP")

    async def test_revoke_active_and_detached_readers(self):
        from pyrogram.raw import types as r
        chat = -1001234567890
        args = {"consumer": "one", "deletes": True}
        start = await self.hub.watch(chat, args, 0.001, None)
        offset = start["_watch_meta"]["next_cursor"]
        await self.hub._raw(self.app, r.UpdateDeleteChannelMessages(
            channel_id=1234567890, messages=[1], pts=1, pts_count=1), {}, {})
        ring = next(iter(self.hub.streams.values())).journal
        self.assertTrue(ring.size)
        other = asyncio.create_task(self.hub.watch(chat, {"consumer": "two"}, 30, None))
        await asyncio.sleep(0)
        for user in (203, 202):
            await self.hub._raw(self.app, r.UpdateChannelParticipant(
                channel_id=1234567890, date=1, actor_id=1, user_id=user, qts=1), {}, {})
            if user == 203:
                self.assertEqual(len(self.hub.streams), 2)
        with self.assertRaises(HarnessError) as stopped:
            await asyncio.wait_for(other, 1)
        self.assertEqual(stopped.exception.code, "ACCESS_DENIED")
        self.assertFalse(self.hub.streams or self.hub.handlers or ring.size or ring.rows)
        with self.assertRaises(HarnessError) as gone:
            await self.hub.watch(chat, dict(args, cursor=offset), 1, None)
        self.assertEqual(gone.exception.code, "EVENT_GAP")

    async def test_scope_identity_and_grant_changes(self):
        args = {"consumer": "bot", "_allowed": ["73", "74"]}
        row = await self.hub.watch(73, args, 0.001, None, account="work")
        opts = dict(args, cursor=row["_watch_meta"]["next_cursor"])
        for chat, alias, kwargs in [(74, "work", opts), (73, "home", opts), (73, "work", dict(opts, _allowed=["73"]))]:
            with self.assertRaises(HarnessError) as wrong:
                await self.hub.watch(chat, kwargs, 0.01, None, account=alias)
            self.assertEqual(wrong.exception.code, "INVALID_CURSOR")
        self.app.me.id = 303
        with self.assertRaises(HarnessError) as changed:
            await self.hub.watch(73, opts, 0.01, None, account="work")
        self.assertEqual(changed.exception.code, "EVENTS_UNAVAILABLE")
        self.assertFalse(self.hub.streams)

    async def test_small_large_oversize_and_slow_reader(self):
        from tgharness.core import event_replay as replay
        ring = replay.Journal("sample")
        for i in range(500):
            ring.append({"id": i})
        self.assertEqual(len(ring.rows), replay.MAX_ROWS)
        with self.assertRaises(HarnessError) as behind:
            await ring.read(0, None, 1, None)
        self.assertEqual(behind.exception.code, "EVENT_GAP")
        for i in range(100):
            ring.append({"text": "آ" * 4096})
        self.assertEqual(ring.size, sum(map(len, ring.rows)))
        self.assertLessEqual(ring.size, replay.MAX_BYTES)
        self.assertLess(len(ring.rows), replay.MAX_ROWS)
        before = ring.tail
        ring.append({"text": "x" * replay.MAX_BYTES})
        self.assertEqual(ring.size, 0)
        with self.assertRaises(HarnessError) as large:
            await ring.read(before, None, 1, None)
        self.assertEqual(large.exception.code, "EVENT_GAP")
        ring.append({"id": 99})

        async def slow(row):
            self.assertEqual(row["id"], 99)
            for i in range(70):
                ring.append({"id": i})

        with self.assertRaises(HarnessError) as lag:
            await ring.read(ring.tail - 1, None, 1, slow)
        self.assertEqual(lag.exception.code, "EVENT_GAP")

    async def test_forbidden_channel_and_duplicate_reader(self):
        from pyrogram.raw import types as r
        chat = -1001234567890
        args = {"consumer": "worker"}
        active = asyncio.create_task(self.hub.watch(chat, args, 30, None))
        await asyncio.sleep(0)
        with self.assertRaises(HarnessError) as busy:
            await self.hub.watch(chat, args, 0.01, None)
        self.assertEqual(busy.exception.code, "BUSY")
        forbidden = r.ChannelForbidden(id=1234567890, access_hash=1, title="private")
        await self.hub._raw(self.app, r.UpdateChannel(channel_id=forbidden.id), {}, {forbidden.id: forbidden})
        self.assertFalse(self.hub.streams)
        with self.assertRaises(HarnessError) as error:
            await asyncio.wait_for(active, 1)
        self.assertEqual(error.exception.code, "ACCESS_DENIED")
