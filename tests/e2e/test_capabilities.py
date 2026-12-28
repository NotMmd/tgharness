"""Predict actions from evidence. No probe sends, history, file streams or roster scans."""
import unittest

from . import test_mcp_stdio as wire
from .base import OfflineCase

CLI = ("--agent", "--account", "work", "capabilities", "--chat")
ARGS = dict(account="work", chat_id=wire.CHAT)
ACTIONS = {"read", "send", "pin", "delete", "download", "manage_members"}


class Checks(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def snapshot(self, result):
        self.assertTrue(result["ok"], result)
        self.assertNotIn("PRIVATE", str(result))
        data = result["data"]
        self.assertEqual(data["auth"], "verified")
        self.assertEqual((data["user_id"], data["chat_id"]), ("202", wire.CHAT))
        rows = data["capabilities"]
        self.assertEqual(set(rows), ACTIONS)
        for item in rows.values():
            self.assertIn(item["status"], {"allowed", "denied", "unknown"})
            self.assertTrue(item["reason"])
            self.assertEqual(item["fork"], "supported")
            self.assertTrue(item["runtime"])
            self.assertTrue(item["telegram"]["reason"])
        self.assertEqual(rows["pin"]["telegram"]["status"], "allowed")
        for key in ("pin", "manage_members"):
            self.assertEqual(rows[key]["status"], "denied")
        for marker in ("writes", "roster", "streams", "handlers"):
            self.assertFalse((self.home / marker).exists(), marker)
        # Config creates the directory even when no file was requested.
        self.assertFalse(list((self.home / "downloads").glob("*")))
        return rows


class CLIReport(Checks):
    def test_cli_direct_and_ipc(self):
        first = self.snapshot(self.invoke("--direct", *CLI, "@example"))
        self.assertEqual(first["read"]["status"], "allowed")
        self.assertEqual(first["send"]["host"], "reviewed")
        self.assertEqual(first["send"]["status"], "unknown")
        self.assertEqual(first["download"]["status"], "denied")
        self.start_server()
        result = self.invoke(*CLI, wire.CHAT)
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(first, self.snapshot(result))
        self.assertEqual(self.snapshot(self.invoke("--account", "work", "capabilities", "--chat", wire.CHAT))
                         ["download"]["host"], "enabled")

    def test_local_never_means_logged_in(self):
        self.socket.touch()  # unsafe: a local-only inspection must not connect
        result = self.invoke(*CLI, "@example", "--local")
        self.assertEqual(result["meta"]["transport"], "local")
        data = result["data"]
        self.assertEqual(data["auth"], "unknown")
        self.assertNotIn("user_id", data)
        self.assertNotIn("chat_id", data)
        self.assertEqual(set(data["capabilities"]), ACTIONS)
        for row in data["capabilities"].values():
            self.assertNotEqual(row["status"], "allowed")
            self.assertEqual(row["telegram"]["status"], "unknown")
        self.assertFalse(list(self.home.rglob("*.session*")))
        self.assertFalse((self.home / "sessions" / ".tgharness-limits").exists())

    def test_identity_and_scope_required(self):
        self.assertEqual(self.invoke("--agent", "capabilities", "--chat", wire.CHAT, code=1)
                         ["error"]["code"], "ACCOUNT_REQUIRED")
        (self.home / "wrong-self").touch()
        self.assertEqual(self.invoke(*CLI, wire.CHAT, code=1)["error"]["code"], "TARGET_MISMATCH")
        self.assertFalse((self.home / "writes").exists())

    def test_limits_snapshot_does_not_reserve_another_call(self):
        self.invoke("--agent", "--account", "work", "limits-set", "--read", "3")
        self.start_server()
        read = self.snapshot(self.invoke(*CLI, wire.CHAT))["read"]
        self.assertEqual((read["status"], read["runtime"]), ("denied", "read_limit"))
        self.assertGreater(read["retry_after"], 0)
        self.assertEqual(self.invoke("--account", "work", "limits")["data"]["remaining"]["read"], 0)


@unittest.skipUnless(wire.SDK, "install the mcp extra")
class MCPReport(Checks):
    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    def test_host_scope_and_filtered_tools(self):
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--tools", "tg_capabilities", "--writes", "reviewed",
                      "--download-mib", "1")
        self.assertEqual(self.tool("capabilities", account="work", chat_id="73")["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("capabilities", **ARGS, local=True)["error"]["code"], "INVALID_ARGUMENT")
        rows = self.snapshot(self.tool("capabilities", **ARGS))
        self.assertTrue(all(item["status"] == "denied" for item in rows.values()))
        self.assertNotIn("tg_", str(rows))

    def test_preview_is_not_execution(self):
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--writes", "preview", "--download-mib", "1")
        rows = self.snapshot(self.tool("capabilities", **ARGS))
        self.assertEqual(rows["download"]["host"], "enabled")
        self.assertEqual(rows["send"]["host"], "preview_only")
        self.assertEqual(rows["send"]["status"], "denied")
        self.assertFalse(self.tool("batch", account="work", requests=[dict(id="x", op="capabilities",
                         args={"chat_id": wire.CHAT})])["data"][0]["ok"])

    def describe(self, name):
        result = self.rpc("tools/call", name="tg_tool_describe", arguments={"name": name})
        return result["result"]["structuredContent"]

    def test_discovery_uses_active_tools_and_telegram_can_deny(self):
        self.start_server()
        self.open_mcp("--allow", wire.ALLOW, "--discovery", "--profile", "assistant", "--writes", "reviewed")
        self.assertTrue(self.describe("tg_capabilities")["ok"])
        before = self.snapshot(self.tool("capabilities", **ARGS))
        self.assertEqual(before["send"]["status"], "denied")
        self.assertTrue(self.describe("tg_send")["ok"])
        (self.home / "restricted").touch()
        data = self.tool("capabilities", **ARGS)["data"]
        row = data["capabilities"]["send"]
        self.assertEqual(row["host"], "reviewed")
        self.assertEqual((row["status"], row["telegram"]["status"]), ("denied", "denied"))
        self.assertFalse((self.home / "writes").exists())
