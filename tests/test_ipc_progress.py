"""Bounded, request-scoped byte updates. The final response is still mandatory."""
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from tgharness.core.errors import HarnessError
from tgharness.core.ipc import _ByteProgress, config, send_ipc_command


class ProgressFrames(unittest.IsolatedAsyncioTestCase):
    async def test_burst_and_frame_budget_reserve_a_final_update(self):
        out = Mock(drain=AsyncMock())
        counter = _ByteProgress(out, "r1")
        await counter.add(10)
        counter.next_at = float("inf")
        for _ in range(100):
            await counter.add(1)
        self.assertEqual(out.write.call_count, 1)
        for _ in range(100):
            counter.next_at = 0
            await counter.add(1)
        await counter.flush()
        await counter.flush()
        frames = [json.loads(call.args[0]) for call in out.write.call_args_list]
        self.assertEqual(len(frames), 32)
        self.assertEqual(frames[0], {"request_id": "r1", "progress_bytes": 10})
        self.assertEqual(frames[-1], {"request_id": "r1", "progress_bytes": 210})

    async def exchange(self, updates, callback, *, timeout=2, legacy=False):
        received = []

        async def daemon(reader, writer):
            try:
                request = json.loads(await reader.readline())
                received.append(request["command"])
                op = request["command"] if legacy else "download"
                final = {"ok": not legacy, "meta": {"operation": op, "request_id": "r1"}}
                for frame in [*updates, final]:
                    writer.write(json.dumps(frame).encode() + b"\n")
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "p.sock"
            async with await asyncio.start_unix_server(daemon, str(path)):
                with patch.object(config, "ipc_socket", path):
                    try:
                        return await send_ipc_command("download", {}, timeout=timeout, request_id="r1",
                                                      on_progress=callback)
                    finally:
                        self.assertEqual(received, ["scoped.progress.v1.download"])

    async def test_transfer_can_outlive_timeout_with_progress(self):
        # Each callback finishes promptly; the sum exceeds the metadata deadline.
        updates = [dict(request_id="r1", progress_bytes=n) for n in range(1, 5)]
        async def receive(count):
            await asyncio.sleep(0.07)
        reply = await self.exchange(updates, receive, timeout=0.2)
        self.assertTrue(reply["ok"])

    async def test_local_read_has_deadline_but_local_upload_does_not(self):
        async def delayed():
            await asyncio.sleep(0.12)
            return b'{"ok":true,"meta":{"request_id":"r1"}}\n'

        reader = Mock(readline=AsyncMock(side_effect=delayed))
        writer = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        with patch("asyncio.open_unix_connection", AsyncMock(return_value=(reader, writer))), \
                patch("tgharness.core.ipc._account_binding", return_value={}):
            async def send(name):
                return await send_ipc_command("local_cli", {"operations": [{"command": name}]},
                                              timeout=0.05, request_id="r1", account_names=["work"])
            with self.assertRaises(HarnessError):
                await send("history")
            self.assertTrue((await send("send-media"))["ok"])

    async def test_invalid_updates_never_reach_callback(self):
        good = {"request_id": "r1", "progress_bytes": 5}
        for bad in (dict(good, request_id="r2", progress_bytes=6), dict(good, progress_bytes=True),
                    dict(good, progress_bytes=6, path="private"), good, dict(good, progress_bytes=4),
                    dict(good, progress_bytes=2**53)):
            receive = AsyncMock()
            with self.subTest(bad=bad), self.assertRaises(HarnessError) as err:
                await self.exchange([good, bad], receive)
            self.assertEqual(err.exception.code, "OUTCOME_UNKNOWN")
            receive.assert_awaited_once_with(5)
        receive = AsyncMock()
        with self.assertRaises(HarnessError):
            await self.exchange([dict(good, progress_bytes=i) for i in range(1, 34)], receive)
        self.assertEqual(receive.await_count, 32)

    async def test_legacy_fails_closed_and_writes_never_opt_in(self):
        receive = AsyncMock()
        with self.assertRaises(HarnessError) as err:
            await self.exchange([], receive, legacy=True)
        self.assertEqual(err.exception.code, "DAEMON_OUTDATED")
        with self.assertRaises(ValueError):
            await send_ipc_command("agent_write", {}, request_id="r1", on_progress=receive)
        receive.assert_not_awaited()

    async def test_blocked_callback_cannot_extend_deadline(self):
        entered = asyncio.Event()

        async def blocked(count):
            entered.set()
            await asyncio.Event().wait()

        with self.assertRaises(HarnessError) as err:
            await asyncio.wait_for(self.exchange([{"request_id": "r1", "progress_bytes": 5}],
                                                 blocked, timeout=0.3), 2)
        self.assertTrue(entered.is_set())
        self.assertEqual(err.exception.code, "OUTCOME_UNKNOWN")
