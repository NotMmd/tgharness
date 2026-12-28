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
