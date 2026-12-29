import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock

from tgharness.core import limits
from tgharness.core.router import dispatch_request


class ReadCancellation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "work.session"
        cfg = Obj(account=lambda name: Obj(name=name, protocol="mtproto", session_file=self.path), ipc_timeout=10)
        self.app = Obj(get_me=AsyncMock(return_value=Obj(id=202, username="test")))
        self.pool = Obj(config=cfg, persistent=True, get=AsyncMock(return_value=self.app))

    def read(self, rid):
        args = {"op": "identity", "inputs": {}, "allowed": ["self"]}
        return asyncio.create_task(dispatch_request(self.pool, "mcp_read", args,
                                                    request_id=rid, account_names=["work"]))

    def batch(self, timeout_ms=10000):
        args = {"requests": [{"op": "identity", "id": key, "timeout_ms": timeout_ms} for key in ("a", "b")],
                "enabled": ["identity"], "allowed": ["self"]}
        return asyncio.create_task(dispatch_request(self.pool, "mcp_batch", args, account_names=["work"]))

    async def cancel(self, task):
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)

    async def test_last_subscriber_drains_read_and_releases_only_slot(self):
        limits.configure(self.path, {"parallel": 1, "wait_ms": 0})
        started, stopped = asyncio.Event(), asyncio.Event()

        async def blocked():
            started.set()
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                stopped.set()

        self.app.get_me.side_effect = blocked
        first, second = self.read("first"), self.read("second")
        await asyncio.wait_for(started.wait(), 2)
        await self.cancel(second)
        self.assertFalse(stopped.is_set())
        await self.cancel(first)
        self.assertTrue(stopped.is_set())
        self.assertFalse(self.pool.pending_reads)
        self.app.get_me.side_effect = None
        result = await asyncio.wait_for(self.read("retry"), 2)
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.app.get_me.await_count, 2)

    async def test_first_disconnect_preserves_other_request_id_and_one_read(self):
        started, resume = asyncio.Event(), asyncio.Event()

        async def blocked():
            started.set()
            await resume.wait()
            return Obj(id=202, username="test")

        self.app.get_me.side_effect = blocked
        first, second = self.read("first"), self.read("second")
        await asyncio.wait_for(started.wait(), 2)
        await self.cancel(first)
        resume.set()
        result = await asyncio.wait_for(second, 2)
        self.assertEqual(result["data"]["id"], "202")
        self.assertEqual(result["meta"]["request_id"], "second")
        self.assertTrue(result["meta"]["coalesced"])
        self.app.get_me.assert_awaited_once()
        self.assertFalse(self.pool.pending_reads)

    async def test_batch_cancellation_drains_even_the_slower_child(self):
        started, release = asyncio.Event(), asyncio.Event()
        stopped = []

        async def blocked():
            if self.app.get_me.await_count == 2:
                started.set()
            try:
                await asyncio.Future()
            finally:
                if stopped:
                    await release.wait()
                stopped.append(asyncio.current_task())

        self.app.get_me.side_effect = blocked
        batch = self.batch()
        await asyncio.wait_for(started.wait(), 2)
        batch.cancel()
        try:
            done, _ = await asyncio.wait({batch}, timeout=0.05)
            self.assertFalse(done, "batch returned before both leases were released")
        finally:
            release.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(batch, 2)
        self.assertEqual(len(stopped), 2)
        self.assertTrue(all(task.done() for task in stopped))
        self.pool.get.assert_awaited_once()

    async def test_batch_disconnect_cancels_and_drains_shared_startup(self):
        started, closed = asyncio.Event(), asyncio.Event()

        async def open_client(name):
            started.set()
            try:
                await asyncio.Future()
            finally:
                await asyncio.sleep(0)
                closed.set()

        self.pool.get.side_effect = open_client
        batch = self.batch()
        await asyncio.wait_for(started.wait(), 2)
        await self.cancel(batch)
        self.assertTrue(closed.is_set())
        self.pool.get.assert_awaited_once()
        self.app.get_me.assert_not_awaited()

    async def test_disconnect_during_timed_out_startup_does_not_interrupt_cleanup(self):
        closing, resume, closed = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def open_client(name):
            try:
                await asyncio.Future()
            finally:
                closing.set()
                await resume.wait()
                closed.set()

        self.pool.get.side_effect = open_client
        batch = self.batch(timeout_ms=250)
        await asyncio.wait_for(closing.wait(), 2)
        batch.cancel()
        resume.set()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(batch, 2)
        self.assertTrue(closed.is_set())
        self.pool.get.assert_awaited_once()
        self.app.get_me.assert_not_awaited()
