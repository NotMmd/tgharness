"""Read-only, reference-based MCP resources over the real stdio and IPC paths."""
import asyncio
import json
import sys
import unittest

from . import test_mcp_stdio as wire
from .base import OfflineCase

REF = f"m1:202:{wire.CHAT}:42:7"
MESSAGE = f"tgharness://message/work/{REF}"
THREAD = f"tgharness://thread/work/{REF}"


@unittest.skipUnless(wire.SDK, "install the mcp extra")
class Resources(OfflineCase):
    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    def templates(self):
        response = self.rpc("resources/templates/list")
        self.assertIn("result", response)
        return [row["uriTemplate"] for row in response["result"]["resourceTemplates"]]

    def read(self, uri):
        reply = self.rpc("resources/read", uri=uri)
        self.assertIn("result", reply)
        result = reply["result"]
        self.assertEqual((result["ttlMs"], result["cacheScope"]), (0, "private"))
        item, = result["contents"]
        self.assertEqual((item["uri"], item["mimeType"]), (uri, "application/json"))
        return json.loads(item["text"])

    def test_reads_match_tools(self):
        self.configure()
        self.start_server()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "8")
        self.open_mcp("--allow", wire.ALLOW, "--profile", "reader")
        self.assertEqual(self.templates(), ["tgharness://message/{account}/{+ref}", "tgharness://thread/{account}/{+ref}"])
        for uri, op in ((MESSAGE, "inspect"), (THREAD, "replies")):
            result = self.read(uri)
            self.assertTrue(result["ok"])
            self.assertEqual(result["meta"]["operation"], op)
            self.assertEqual(result["meta"]["account"], "work")
            self.assertEqual(result["data"], self.tool(op, account="work", ref=REF)["data"])
        self.assertEqual([r["id"] for r in result["data"]], ["44", "43"])
        self.assertEqual(self.rpc("resources/list")["result"]["resources"], [])
        self.assertFalse((self.home / "writes").exists())

    def test_list_is_empty_and_templates_follow_activation(self):
        self.open_mcp("--allow", wire.ALLOW, "--discovery", "--profile", "minimal")
        response = self.rpc("resources/list")
        self.assertIn("result", response)
        self.assertEqual(response["result"]["resources"], [])
        self.assertEqual(self.templates(), [])
        self.assertIn("error", self.rpc("resources/read", uri=MESSAGE))
        selected = self.rpc("tools/call", name="tg_tool_describe", arguments={"name": "tg_inspect"})
        self.assertTrue(selected["result"]["structuredContent"]["ok"])
        self.assertEqual(self.templates(), ["tgharness://message/{account}/{+ref}"])
        self.assertIn("error", self.rpc("resources/read", uri=THREAD))
        self.assertFalse(self.config.exists())

    def test_revocation_on_same_connection(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW)
        self.assertEqual(self.read(MESSAGE)["data"]["ref"], REF)
        original = self.config.read_text()
        for change in ("session_name: office, enabled: false", "session_name: another"):
            self.config.write_text(original.replace("session_name: office", change))
            self.assertEqual(self.rpc("resources/read", uri=MESSAGE).get("error", {}).get("code"), -32002)
        self.config.unlink()
        self.assertEqual(self.rpc("resources/read", uri=THREAD)["error"]["code"], -32002)

    def test_revoked_chat_while_read_in_flight(self):
        from mcp import types
        from mcp.shared.exceptions import MCPError
        from unittest.mock import patch
        from tgharness.core.config import Config
        from tgharness.mcp_server import Bridge

        self.configure()
        bridge = Bridge([wire.ALLOW])
        request = types.ReadResourceRequestParams(uri=MESSAGE)

        async def revoke(*args, **kwargs):
            bridge.scope["work"] = ["73"]
            return {"ok": True, "data": {"text": "PRIVATE"}, "meta": {"account": "work"}}

        with patch("tgharness.mcp_server.config", Config(self.config)), \
                patch("tgharness.mcp_server.socket_info", return_value={"state": "present"}), \
                patch("tgharness.mcp_server.send_ipc_command", side_effect=revoke) as ipc:
            for _ in range(2):
                with self.assertRaises(MCPError) as caught:
                    asyncio.run(bridge.read_resource(None, request))
                self.assertNotIn("PRIVATE", str(caught.exception))
            ipc.assert_awaited_once()

    def test_oversized_utf8_returns_no_partial_content(self):
        self.configure()
        (self.home / "oversize-caption").touch()
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW)
        reply = self.rpc("resources/read", uri=MESSAGE)
        self.assertEqual(reply.get("error", {}).get("message"), "ITEM_TOO_LARGE")
        self.assertNotIn("result", reply)
        self.assertNotIn("👋", str(reply))

    def test_reject_malformed_ungranted_and_wrong_identity(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--tools", "tg_inspect")
        for uri in (MESSAGE + "?no_rate_limit=true", MESSAGE + "#PRIVATE", MESSAGE + "\n", MESSAGE + "/x",
                    MESSAGE.replace("work", "../work"), MESSAGE.replace(":", "%3A", 2),
                    MESSAGE.replace(REF, "t.me/private/42"), MESSAGE.replace("42:7", "0:7"),
                    MESSAGE.replace(REF, "9" * 5000), "file:///PRIVATE", THREAD,
                    MESSAGE.replace("work", "home"), MESSAGE.replace(wire.CHAT, "12"),
                    MESSAGE.replace("202:", "201:"), MESSAGE.replace("42:7", "42:8")):
            reply = self.rpc("resources/read", uri=uri)
            self.assertIn(reply["error"]["code"], (-32602, -32002))
            self.assertNotIn("PRIVATE", str(reply))
            self.assertNotIn("result", reply)

    def test_shares_quota_with_tools(self):
        from tgharness.core import limits
        self.configure()
        limits.configure(self.home / "sessions" / "office.session", {"read": 1})
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW)
        self.assertTrue(self.read(MESSAGE)["ok"])
        self.assertEqual(self.tool("inspect", account="work", ref=REF)["error"]["code"], "LOCAL_RATE_LIMIT")
        error = self.rpc("resources/read", uri=MESSAGE)["error"]
        self.assertEqual(error["message"], "LOCAL_RATE_LIMIT")
        self.assertGreater(error["data"]["retry_after"], 0)

    def test_shortcuts_and_identity_are_rechecked(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW)
        key = self.tool("history", account="work", chat_id=wire.CHAT, short_refs=True, limit=1)["data"][0]["ref"]
        uri = MESSAGE.replace(REF, key)
        self.assertEqual(self.read(uri)["data"]["id"], "49")
        (self.home / "switched").touch()
        self.assertEqual(self.rpc("resources/read", uri=uri)["error"]["code"], -32002)

    def test_official_clients(self):
        self.configure()
        self.start_server()
        for mode in ("2026-07-28", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(self.connect(mode))

    async def connect(self, mode):
        from mcp import Client
        from mcp.client.stdio import StdioServerParameters
        spec = StdioServerParameters(command=sys.executable, cwd=self.home, env=self.options["env"],
                                     args=["-I", "-m", "tgharness.cli", "mcp", "--allow", wire.ALLOW])
        async with asyncio.timeout(20), Client(spec, mode=mode) as client:
            self.assertEqual((await client.list_resources()).resources, [])
            self.assertEqual(len((await client.list_resource_templates()).resource_templates), 2)
            item, = (await client.read_resource(MESSAGE)).contents
            self.assertEqual(json.loads(item.text)["data"]["ref"], REF)
