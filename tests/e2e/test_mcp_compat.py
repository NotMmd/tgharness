"""Use the official SDK as an independent stdio client, not an in-process handler."""
import asyncio
import importlib.util
import sys
import unittest

from .base import OfflineCase


@unittest.skipUnless(importlib.util.find_spec("mcp"), "install the mcp extra")
class Compatibility(OfflineCase):
    def test_sdk_client(self):
        self.configure()
        self.start_server()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "8")
        for mode in ("2026-07-28", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(self.connect(mode))

    def test_reader_profile_sdk_client(self):
        self.configure()
        self.start_server()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "8")
        for mode in ("2026-07-28", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(self.connect(mode, "--profile", "reader"))

    async def connect(self, mode, *extra):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters
        spec = StdioServerParameters(command=sys.executable, cwd=self.home, env=self.options["env"],
                                     args=["-I", "-m", "tgharness.cli", "mcp", "--allow", "work:-1001234567890", *extra])
        async with asyncio.timeout(20), Client(spec, mode=mode, read_timeout_seconds=10) as client:
            tools = (await client.list_tools()).tools
            if extra:
                self.assertNotIn("tg_members", {tool.name for tool in tools})
            self.assertIn("tg_history", {tool.name for tool in tools})
            self.assertNotIn("tg_send", {tool.name for tool in tools})
            self.assertEqual(client.protocol_version, "2025-11-25" if mode == "legacy" else mode)
            result = await client.call_tool("tg_history", {"account": "work", "chat_id": "-1001234567890", "limit": 1})
            self.assertFalse(result.is_error)
            self.assertEqual(result.structured_content["data"][0]["id"], "49")
            ref = await client.call_tool("tg_inspect", {"account": "work", "ref": "m1:202:-1001234567890:49:7"})
            self.assertFalse(ref.is_error)
            self.assertEqual(ref.structured_content["data"]["id"], "49")
            group = await client.call_tool("tg_batch", {"account": "work", "requests": [
                {"op": "identity", "id": "a"}, {"op": "history", "id": "b", "args": {"chat_id": "1"}}]})
            self.assertFalse(group.is_error)
            self.assertEqual(group.structured_content["data"][0]["data"]["id"], "202")
            self.assertEqual(group.structured_content["data"][1]["error"]["code"], "ACCESS_DENIED")
            error = await client.call_tool("tg_history", {"account": "work", "chat_id": "1"})
            self.assertTrue(error.is_error)
            self.assertEqual(error.structured_content["error"]["code"], "ACCESS_DENIED")
