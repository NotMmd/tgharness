"""MCP progress tokens and cancellation through an isolated stdio bridge and daemon."""
import asyncio
import json
import sys
import unittest

from . import test_mcp_stdio as wire
from .base import OfflineCase

ARGS = dict(account="work", chat_id=wire.CHAT, message_id=42)


@unittest.skipUnless(wire.SDK, "install the mcp extra")
class Progress(OfflineCase):
    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    def begin(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--parallel", "1")
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--download-mib", "1")

    def cancel(self):
        notice = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": self.seq}}
        self.proc.stdin.write(json.dumps(notice) + "\n")
        self.proc.stdin.flush()

    def test_cancel_download_removes_staging_and_releases_single_slot(self):
        pause = self.home / "pause-file"
        pause.touch()
        self.begin()
        self.send_request("tools/call", name="tg_download", arguments=ARGS)
        self.assert_handler("file started")
        self.cancel()
        self.assert_handler("file stopped")
        pause.unlink()
        # No unsolicited progress or cancelled result may precede this reply.
        self.assertTrue(self.tool("identity", account="work")["ok"])
        self.assertEqual(list((self.home / "downloads").iterdir()), [])
        self.assertTrue(self.tool("download", **ARGS)["ok"])

    def test_cancel_last_read_reaches_history_worker(self):
        pause = self.home / "pause-history"
        pause.touch()
        self.begin()
        args = dict(account="work", chat_id=wire.CHAT, limit=1)
        self.send_request("tools/call", name="tg_history", arguments=args)
        self.assert_handler("history started")
        self.cancel()
        self.assert_handler("history stopped")
        pause.unlink()
        self.assertTrue(self.tool("history", **args)["ok"])

    def test_cancel_submitted_write_does_not_cancel_receipt(self):
        import time

        self.configure()
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--writes", "reviewed")
        ref = dict(account="work", chat_id=wire.CHAT)
        plan = self.tool("send", **ref, text="delayed")["data"]["plan_id"]
        self.approve(plan)
        self.send_request("tools/call", name="tg_send", arguments=dict(ref, text="delayed", execute=plan))
        writes = self.home / "writes"
        end = time.monotonic() + 5
        while not writes.exists() and time.monotonic() < end:
            time.sleep(0.01)
        self.assertTrue(writes.exists())
        self.cancel()
        while True:
            status = self.tool("receipt", **ref, plan_id=plan)["data"]["status"]
            if status == "verified" or time.monotonic() >= end:
                break
            time.sleep(0.05)
        self.assertEqual(status, "verified")
        self.assertEqual(writes.read_text().splitlines(), ["office " + wire.CHAT])

    def test_zero_token_and_silent_default(self):
        import os
        import select

        self.begin()
        args = dict(account="work", chat_id=wire.CHAT, limit=1)
        self.assertTrue(self.tool("history", **args)["ok"])
        self.seq += 1
        meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "progressToken": 0,
                "io.modelcontextprotocol/clientInfo": {"name": "offline", "version": "1"},
                "io.modelcontextprotocol/clientCapabilities": {}}
        req = {"jsonrpc": "2.0", "id": self.seq, "method": "tools/call",
               "params": {"_meta": meta, "name": "tg_history", "arguments": args}}
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        data = b""
        while data.count(b"\n") < 3:
            self.assertTrue(select.select([self.proc.stdout], [], [], wire.TIMEOUT)[0])
            chunk = os.read(self.proc.stdout.fileno(), 65536)
            self.assertTrue(chunk)
            data += chunk
            self.assertLess(len(data), 65536)
        start, end, result = map(json.loads, data.splitlines())
        self.assertEqual(result["id"], self.seq)
        self.assertTrue(result["result"]["structuredContent"]["ok"])
        for value, frame in enumerate((start, end)):
            self.assertEqual(frame["method"], "notifications/progress")
            self.assertEqual(frame["params"]["progressToken"], 0)
            self.assertEqual(frame["params"]["progress"], value)

    def test_sdk_progress(self):
        self.configure()
        self.start_server()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "10")
        (self.home / "many-chunks").touch()
        for mode, mid in (("2026-07-28", 42), ("legacy", 43)):
            with self.subTest(mode=mode):
                asyncio.run(self.progress(mode, mid))

    async def progress(self, mode, mid):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters
        spec = StdioServerParameters(command=sys.executable, cwd=self.home, env=self.options["env"],
                                     args=["-I", "-m", "tgharness.cli", "mcp", "--allow", wire.ALLOW,
                                           "--download-mib", "1"])
        notices = []

        async def receive(value, total, message):
            notices.append((value, total, message))

        async with asyncio.timeout(20), Client(spec, mode=mode) as client:
            reply = await client.call_tool("tg_history", dict(account="work", chat_id=wire.CHAT, limit=1),
                                           progress_callback=receive)
            self.assertFalse(reply.is_error)
            self.assertEqual([n[:2] for n in notices], [(0, 1), (1, 1)])
            notices.clear()
            reply = await client.call_tool("tg_download", dict(ARGS, message_id=mid), progress_callback=receive)
            self.assertFalse(reply.is_error)
            values = [n[0] for n in notices]
            self.assertTrue(values)
            self.assertEqual(values, sorted(set(values)))
            self.assertEqual(values[-1], 9000)
            self.assertTrue(any(0 < value < 9000 for value in values))
            self.assertLessEqual(len(values), 33)
            self.assertTrue(all(total is None for _, total, _ in notices))
            self.assertNotIn(wire.CHAT, str(notices))
            self.assertNotIn("file-", str(notices))
            self.assertNotIn(str(self.home), str(notices))
