import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from tgharness.core import limits
from tgharness.core.router import dispatch_request


class BoundedReads(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "work.session"
        cfg = Obj(account=lambda _, **kwargs: Obj(name="work", protocol="mtproto", session_file=self.path), ipc_timeout=5)
        self.app = Obj(get_me=AsyncMock(return_value=Obj(id=202, username="test")))
        self.pool = Obj(config=cfg, persistent=True, get=AsyncMock(return_value=self.app))

    async def run_batch(self, *items):
        return await dispatch_request(self.pool, "batch", {"requests": list(items)}, account_names=["work"])

    async def test_timeout_cancels_and_releases_only_its_lease(self):
        limits.configure(self.path, {"parallel": 1, "wait_ms": 1000})
        from unittest.mock import patch
        from tgharness.core import router

        # Admission runs in worker threads, not FIFO. Test cancellation of a
        # running read, not expiry while waiting for the sibling's only slot.
        started = asyncio.Event()
        stopped = asyncio.Event()
        perform = router._perform

        async def ordered(*args, **kwargs):
            if kwargs["request_id"] == "other":
                await started.wait()
            return await perform(*args, **kwargs)

        async def slow(*args, **kwargs):
            started.set()
            try:
                await asyncio.sleep(0.5)
            finally:
                stopped.set()
            yield None

        self.app.get_chat_history = slow
        with patch.object(router, "_perform", ordered):
            result = await self.run_batch(
                {"id": "slow", "op": "history", "args": {"chat_id": "12"}, "timeout_ms": 100},
                {"id": "other", "op": "identity"})
        self.assertTrue(stopped.is_set())
        slow, other = result["data"]
        self.assertEqual(slow["error"]["code"], "READ_TIMEOUT")
        self.assertTrue(other["ok"])
        self.assertEqual(limits.status(self.path)["remaining"]["read"], 28)

    async def test_parallel_bounded_order_and_weight(self):
        limits.configure(self.path, {"parallel": 2, "burst": 10, "read": 8})
        active = peak = 0
        async def read():
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.03)
            active -= 1
            return Obj(id=202, username="test")
        self.app.get_me = read
        reply = await self.run_batch(*[{"op": "identity", "id": str(i)} for i in range(8)])
        self.assertEqual(peak, 2)
        self.assertEqual(reply["meta"]["success_count"], 8)
        self.assertEqual([i["id"] for i in reply["data"]], list(map(str, range(8))))
        reply = await self.run_batch({"id": "page", "op": "dialogs", "args": {"scan_limit": 200}})
        self.assertEqual(reply["data"][0]["error"]["code"], "LOCAL_RATE_LIMIT")


    async def test_failed_direct_connection_not_reopened_by_siblings(self):
        self.pool.persistent = False
        self.pool.get.side_effect = type("SessionRevoked", (Exception,), {})()
        reply = await self.run_batch(*[{"op": "identity", "id": str(i)} for i in range(3)])
        self.assertEqual(self.pool.get.await_count, 1)
        self.assertEqual([r["error"]["code"] for r in reply["data"]], ["AUTH_REQUIRED"] * 3)
        self.assertEqual(limits.status(self.path)["remaining"]["connections"], 11)

    async def test_bad_unicode_in_one_response_does_not_erase_siblings(self):
        self.app.get_me.side_effect = [Obj(id=123, username=chr(0xd800)), Obj(id=124, username="ok")]
        reply = await self.run_batch({"op": "identity", "id": "one"}, {"op": "identity", "id": "two"})
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["meta"]["success_count"], 1)
        self.assertEqual([i["data"]["id"] for i in reply["data"] if i["ok"]], ["124"])

    async def test_partial_context_keeps_telegram_cooldown(self):
        chat = Obj(id=12, type=Obj(name="SUPERGROUP"))
        self.app.get_chat = AsyncMock(return_value=chat)
        self.app.get_messages = AsyncMock(side_effect=[
            Obj(id=42, reply_to_message_id=41, chat=chat, text="ok", empty=False, link="https://t.me/example/42"),
            type("FloodPremiumWait", (Exception,), {"value": 45})()])
        reply = await self.run_batch({"id": "context", "op": "context", "args": {"link": "https://t.me/example/42"}})
        self.assertTrue(reply["ok"] and reply["meta"]["partial"])
        self.assertEqual(reply["data"][0]["data"]["target"]["id"], "42")
        self.assertGreater(limits.status(self.path)["cooldown_seconds"], 0)
        frozen = await self.run_batch({"id": "read", "op": "identity"})
        self.assertEqual(frozen["data"][0]["error"]["code"], "FLOOD_WAIT")
        self.app.get_me.assert_not_awaited()


    async def test_last_deadline_cleans_up_incomplete_login(self):
        from unittest.mock import patch
        from tgharness.core import client
        started = asyncio.Event()
        async def initialize():
            started.set()
            await asyncio.sleep(2)
        from tgharness.core.config import AccountConfig
        self.pool.config.account = lambda *a, **kw: AccountConfig("work", "work", True, self.path.parent,
                                                                  None, None, False, True, 10)
        app = Obj(connect=AsyncMock(return_value=True), initialize=initialize, disconnect=AsyncMock(),
                  storage=Obj(user_id=AsyncMock(return_value=202), is_bot=AsyncMock(return_value=0)))
        self.pool.persistent = False
        async def open_client(name):
            return await client.start_authorized_client(cfg=self.pool.config, account=name)
        self.pool.get.side_effect = open_client
        with patch.object(client, "get_client", return_value=app):
            result = await self.run_batch({"op": "identity", "id": "one", "timeout_ms": 200})
        self.assertTrue(started.is_set())
        self.assertEqual(result["data"][0]["error"]["code"], "READ_TIMEOUT")
        app.disconnect.assert_awaited_once()


    async def test_cancel_during_admission_releases_late_file_lease(self):
        import threading
        from unittest.mock import patch
        from tgharness.core import batch
        loop = asyncio.get_running_loop()
        acquired, release = asyncio.Event(), threading.Event()
        lease = tempfile.TemporaryFile()
        self.addCleanup(lease.close)

        def slow_reserve(*args, **kwargs):
            loop.call_soon_threadsafe(acquired.set)
            release.wait(5)
            return lease

        async def expire_during_reserve(coro, timeout):
            # Expire the real wait_for only after the worker owns the lease.
            # On a busy host even starting a worker can exceed the item deadline.
            task = asyncio.create_task(coro)
            try:
                await asyncio.wait_for(acquired.wait(), 3)
                return await asyncio.wait_for(task, 0)
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        with patch.object(limits, "reserve", slow_reserve), patch.object(batch, "asyncio", wraps=asyncio) as clock:
            clock.TimeoutError = asyncio.TimeoutError
            clock.wait_for = expire_during_reserve
            try:
                result = await self.run_batch({"op": "identity", "id": "one", "timeout_ms": 100})
            finally:
                release.set()
            self.assertTrue(acquired.is_set())
            self.assertEqual(result["data"][0]["error"]["code"], "READ_TIMEOUT")
            for _ in range(50):
                if lease.closed:
                    break
                await asyncio.sleep(.01)
            self.assertTrue(lease.closed)
            self.pool.get.assert_not_awaited()
