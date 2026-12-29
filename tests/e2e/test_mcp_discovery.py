"""Progressive tool selection over stdio, without a Telegram connection."""
import asyncio
import sys
import unittest
from contextlib import nullcontext

from . import test_mcp_stdio as wire
from .base import OfflineCase


INITIAL = ["tg_status", "tg_accounts", "tg_tool_search", "tg_tool_describe"]


@unittest.skipUnless(wire.SDK, "install the mcp extra")
class Discovery(OfflineCase):
    # Reuse the JSON-lines driver without inheriting the static catalog tests.
    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc

    def listing(self):
        return {t["name"]: t for t in self.rpc("tools/list")["result"]["tools"]}

    def call(self, tool, **args):
        result = self.rpc("tools/call", name=tool, arguments=args)["result"]
        obj = result["structuredContent"]
        self.assertEqual(result["isError"], not obj["ok"])
        return obj

    def test_read_recovery_not_advertised_without_a_direct_read(self):
        self.open_mcp("--discovery", "--allow", wire.ALLOW, "--tools", "tg_changes")
        match, = self.call("tg_tool_search", query="tg_changes")["data"]
        self.assertNotIn("discover a direct read", match["description"])
        self.assertNotIn("tg_history", str(match))
        self.assertNotIn("tg_inspect", str(match))
        self.assertEqual(list(self.listing()), INITIAL)

    def test_scoped_search_and_selection(self):
        self.open_mcp("--discovery", "--allow", wire.ALLOW, "--profile", "reader", "--writes", "preview",
                      "--tools", "tg_history,tg_inspect,tg_send,tg_members")
        self.assertEqual(list(self.listing()), INITIAL)
        search = self.call("tg_tool_search", query="TG_HISTORY")
        self.assertEqual(search["meta"]["transport"], "local")
        hit, = search["data"]
        self.assertEqual(set(hit), {"name", "description"})
        self.assertEqual(hit["name"], "tg_history")
        self.assertEqual(list(self.listing()), INITIAL)
        self.assertEqual(self.rpc("tools/call", name="tg_history", arguments={})["error"]["code"], -32602)
        described = self.call("tg_tool_describe", name="tg_history")
        self.assertEqual(described["meta"]["transport"], "local")
        tools = self.listing()
        self.assertEqual(list(tools), INITIAL + ["tg_history"])
        self.assertEqual(described["data"], {"name": "tg_history", "inputSchema": tools["tg_history"]["inputSchema"]})
        self.assertEqual(self.call("tg_history")["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse(self.config.exists())

    def test_filtered_names_and_private_arguments_never_escape(self):
        self.open_mcp("--discovery", "--allow", wire.ALLOW, "--profile", "reader", "--writes", "preview",
                      "--tools", "tg_reactions,tg_history,tg_send,tg_members")
        for name in ("tg_missing", "tg_members", "tg_send", "tg_dialogs", "tg_resolve", "tg_emoji", "tg_search_global"):
            with self.subTest(name=name):
                self.assertEqual(self.call("tg_tool_search", query=name)["data"], [])
                denied = self.call("tg_tool_describe", name=name)
                self.assertEqual(denied["error"]["code"], "UNKNOWN_TOOL")
                self.assertNotIn(name, str(denied))
                self.assertEqual(self.rpc("tools/call", name=name, arguments={})["error"]["code"], -32602)
        for args in ({}, {"query": "  "}, {"query": 1}, {"query": "x" * 129},
                     {"query": "tg_", "limit": 21}, {"query": "tg_", "limit": 0},
                     {"query": "tg_", "limit": True}, {"query": "tg_", "limit": 1.0},
                     {"query": "tg_", "private": "PRIVATE"}):
            reply = self.call("tg_tool_search", **args)
            self.assertEqual(reply["error"]["code"], "INVALID_ARGUMENT")
            self.assertNotIn("PRIVATE", str(reply))
        for args in ({"name": "history"}, {"name": "TG_HISTORY"}, {"name": ["tg_history"]},
                     {"name": "tg_history", "arguments": {"text": "PRIVATE"}}):
            reply = self.call("tg_tool_describe", **args)
            self.assertEqual(reply["error"]["code"], "INVALID_ARGUMENT")
            self.assertNotIn("PRIVATE", str(reply))
        self.assertEqual(list(self.listing()), INITIAL)
        self.assertEqual(len(self.call("tg_tool_search", query="tg_", limit=1)["data"]), 1)
        hits = self.call("tg_tool_search", query="chronological chat")["data"]
        self.assertEqual([hit["name"] for hit in hits], ["tg_history"])
        self.call("tg_tool_describe", name="tg_reactions")
        for hidden in ("tg_dialogs", "tg_resolve", "tg_emoji"):
            self.assertNotIn(hidden, str(self.listing()))

    def test_sdk_selection_and_notifications(self):
        self.configure()
        self.start_server()
        for mode in ("2026-07-28", "legacy"):
            with self.subTest(mode=mode):
                asyncio.run(self.connect(mode))

    async def connect(self, mode):
        from mcp import Client, types
        from mcp.client.stdio import StdioServerParameters
        from mcp.shared.subscriptions import ToolsListChanged

        notices = asyncio.Queue()

        async def receive(message):
            await notices.put(message)

        spec = StdioServerParameters(command=sys.executable, cwd=self.home, env=self.options["env"],
                                     args=["-I", "-m", "tgharness.cli", "mcp", "--allow", wire.ALLOW, "--discovery"])
        async with asyncio.timeout(20), Client(spec, mode=mode, message_handler=receive) as client:
            self.assertEqual(client.protocol_version, "2025-11-25" if mode == "legacy" else mode)
            if mode == "legacy":
                self.assertTrue(client.server_capabilities.tools.list_changed)
            else:
                # Forcing a version skips the SDK's automatic discovery probe.
                info = await client.session.send_discover(mode)
                self.assertTrue(info["capabilities"]["tools"]["listChanged"])
            self.assertEqual([t.name for t in (await client.list_tools()).tools], INITIAL)
            async with (nullcontext() if mode == "legacy" else client.listen(tools_list_changed=True)) as sub:
                if sub is not None:
                    self.assertTrue(sub.honored.tools_list_changed)
                selected = await client.call_tool("tg_tool_describe", {"name": "tg_history"})
                self.assertFalse(selected.is_error)
                # The SDK also tees subscribed events to the raw message handler.
                self.assertIsInstance(await notices.get(), types.ToolListChangedNotification)
                if sub is not None:
                    self.assertIsInstance(await anext(sub), ToolsListChanged)
                tools = (await client.list_tools()).tools
                self.assertEqual([t.name for t in tools], INITIAL + ["tg_history"])
                self.assertEqual(tools[-1].input_schema, selected.structured_content["data"]["inputSchema"])
                for name in ("tg_history", "tg_status", "tg_send"):
                    result = await client.call_tool("tg_tool_describe", {"name": name})
                    self.assertEqual(result.is_error, name == "tg_send")
                result = await client.call_tool("tg_history", {"account": "work", "chat_id": wire.CHAT, "limit": 1})
                self.assertEqual(result.structured_content["data"][0]["id"], "49")
                denied = await client.call_tool("tg_history", {"account": "work", "chat_id": "73"})
                self.assertEqual(denied.structured_content["error"]["code"], "ACCESS_DENIED")
                self.assertTrue(notices.empty())

    def test_batch_children_and_link_suggestions_require_selection(self):
        self.configure()
        self.start_server()
        self.open_mcp("--discovery", "--allow", wire.ALLOW, "--profile", "reader", "--tools",
                      "tg_batch,tg_resolve,tg_inspect,tg_members")
        batch = self.call("tg_tool_describe", name="tg_batch")["data"]
        op = batch["inputSchema"]["properties"]["requests"]["items"]["properties"]["op"]
        self.assertIn("tg_tool_describe", op["description"])
        link = {"link": "t.me/c/1234567890/7/42"}
        rows = [{"id": "link", "op": "resolve", "args": link},
                {"id": "detail", "op": "inspect", "args": {"chat_id": wire.CHAT, "message_id": 42}},
                {"id": "filtered", "op": "history"}, {"id": "outside", "op": "members"},
                {"id": "unknown", "op": "made_up"}]
        denied = self.call("tg_batch", account="work", requests=rows)["data"]
        self.assertEqual([r["error"]["code"] for r in denied], ["ACCESS_DENIED"] * len(rows))
        self.assertEqual({r["op"] for r in denied}, {"batch"})
        self.call("tg_tool_describe", name="tg_resolve")
        self.assertEqual(self.call("tg_resolve", account="work", **link)["data"]["actions"], [])
        result = self.call("tg_batch", account="work", requests=rows)["data"]
        self.assertEqual(result[0]["data"]["actions"], [])
        self.assertTrue(all(r["error"]["code"] == "ACCESS_DENIED" for r in result[1:]))
        self.call("tg_tool_describe", name="tg_inspect")
        schema = self.listing()["tg_batch"]["inputSchema"]
        self.assertEqual(schema["properties"]["requests"]["items"]["properties"]["op"]["description"],
                         "Enabled reads: resolve, inspect")
        result = self.call("tg_batch", account="work", requests=rows)["data"]
        self.assertEqual([a["op"] for a in result[0]["data"]["actions"]], ["inspect"])
        self.assertEqual(result[1]["data"]["id"], "42")
        self.assertTrue(all(r["error"]["code"] == "ACCESS_DENIED" for r in result[2:]))

    def test_preview_selection_preserves_write_gate(self):
        self.configure()
        self.open_mcp("--discovery", "--allow", wire.ALLOW, "--writes", "preview", "--tools", "tg_send")
        self.assertEqual(self.call("tg_status")["data"]["writes"], "off")
        body = dict(account="work", chat_id=wire.CHAT, text="PRIVATE")
        self.assertEqual(self.rpc("tools/call", name="tg_send", arguments=body)["error"]["code"], -32602)
        schema = self.call("tg_tool_describe", name="tg_send")["data"]["inputSchema"]
        self.assertNotIn("execute", schema["properties"])
        self.assertEqual(self.call("tg_status")["data"]["writes"], "preview")
        reply = self.call("tg_send", **body, execute="PRIVATE")
        self.assertEqual(reply["error"]["code"], "INVALID_ARGUMENT")
        self.assertNotIn("PRIVATE", str(reply))
        self.assertFalse((self.home / "writes").exists())

    def test_activation_preserves_earlier_batch_snapshots(self):
        from tgharness.mcp_server import Bridge

        async def activate():
            bridge = Bridge([wire.ALLOW], discovery=True)
            initial = bridge.listing
            before = await bridge.execute("tool_describe", {"name": "tg_batch"}, "a")
            listing = bridge.listing
            self.assertEqual((listing.cache_scope, listing.ttl_ms), ("private", 0))
            await bridge.execute("tool_describe", {"name": "tg_history"}, "b")
            self.assertEqual([t.name for t in initial.tools], INITIAL)
            self.assertNotIn("Enabled reads: history", str(before))
            self.assertNotIn("Enabled reads: history", str(listing))
            self.assertIn("Enabled reads: history", str(bridge.listing))
            self.assertEqual([t.name for t in Bridge([wire.ALLOW], discovery=True).listing.tools], INITIAL)

        asyncio.run(activate())

    def test_no_grants(self):
        self.open_mcp("--discovery")
        self.assertEqual(list(self.listing()), INITIAL)
        self.assertEqual(self.call("tg_accounts")["data"], [])
        self.assertEqual(self.call("tg_tool_search", query="history")["data"], [])
        self.assertEqual(self.call("tg_tool_describe", name="tg_history")["error"]["code"], "UNKNOWN_TOOL")
        self.assertFalse(self.config.exists())

    def test_static_profile_has_no_discovery_or_notifications(self):
        self.open_mcp("--allow", wire.ALLOW, "--profile", "minimal")
        caps = self.rpc("server/discover")["result"]["capabilities"]
        self.assertFalse(caps["tools"].get("listChanged"))
        self.assertEqual(list(self.listing()), INITIAL[:2] + ["tg_resolve", "tg_inspect", "tg_context", "tg_history"])
        for name in INITIAL[2:]:
            self.assertEqual(self.rpc("tools/call", name=name, arguments={})["error"]["code"], -32602)
