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
