"""End-to-end stdio tests with a separate process and no Telegram network."""
import importlib.util
import json
import select
import signal
import subprocess
import sys
import unittest

from .base import OfflineCase, TIMEOUT

SDK = importlib.util.find_spec("mcp") is not None
CHAT = "-1001234567890"
ALLOW = "work:" + CHAT


class Entry(OfflineCase):
    def test_mcp_help_and_lazy_install(self):
        cmd = [sys.executable, "-I", "-m", "tgharness.cli"]
        result = subprocess.run([*cmd, "mcp", "--help"], timeout=TIMEOUT, **self.options)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--allow", result.stdout)
        if not SDK:
            result = subprocess.run([*cmd, "mcp"], timeout=TIMEOUT, **self.options)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, "")
            self.assertIn("3.11", result.stderr)
            self.assertIn("tgharness[mcp]", result.stderr)

@unittest.skipUnless(SDK, "install the mcp extra")
class Wire(OfflineCase):
    def open_mcp(self, *args):
        opts = dict(self.options, stdin=subprocess.PIPE)
        self.proc = subprocess.Popen([sys.executable, "-I", "-m", "tgharness.cli", "mcp", *args], **opts)
        self.addCleanup(self.close_mcp)
        self.seq = 0

    def close_mcp(self):
        try:
            out, err = self.proc.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.communicate()
            self.fail("MCP did not exit on EOF")
        self.assertEqual((self.proc.returncode, out, err), (0, "", ""))

    def send_request(self, method, **params):
        self.seq += 1
        params["_meta"] = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                           "io.modelcontextprotocol/clientInfo": {"name": "offline", "version": "1"},
                           "io.modelcontextprotocol/clientCapabilities": {}}
        req = {"jsonrpc": "2.0", "method": method, "params": params, "id": self.seq}
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()

    def rpc(self, method, **params):
        self.send_request(method, **params)
        self.assertTrue(select.select([self.proc.stdout], [], [], TIMEOUT)[0])
        line = self.proc.stdout.readline()
        self.assertTrue(line, "MCP closed before responding")
        result = json.loads(line)
        self.assertEqual(result["id"], self.seq)
        return result

    def tool(self, name, **args):
        reply = self.rpc("tools/call", name="tg_" + name, arguments=args)
        self.assertIn("result", reply)
        result = reply["result"]
        obj = result["structuredContent"]
        self.assertEqual(result["isError"], not obj["ok"])
        self.assertTrue(result["content"][0]["text"])
        return obj

    def test_public_tools_scoped_metadata(self):
        self.configure()
        self.start_server()
        self.open_mcp('--allow', 'work:74', '--tools', 'tg_profile')
        reply = self.tool('profile', account='work', chat_id='74', miniapp='Store')
        self.assertEqual(reply['data']['miniapp']['title'], 'Example')
        self.assertNotIn('PRIVATE', str(reply))
        self.assertFalse(self.tool('profile', account='work', chat_id='73', miniapp='Store')['ok'])

    def test_public_tools_are_not_chat_grants(self):
        self.open_mcp('--allow', ALLOW)
        names = {item['name'] for item in self.rpc('tools/list')['result']['tools']}
        self.assertFalse({'tg_wallet', 'tg_miniapp'} & names)

    def test_miniapp_run(self):
        self.configure()
        (self.home / "fake-browser").touch()
        self.start_server()
        self.open_mcp('--allow', 'work:74', '--allow-app', 'work:74:Store=https://shop.example.org',
                      '--writes', 'reviewed', '--tools', 'tg_miniapp_run,tg_receipt')
        args = dict(account='work', chat_id='74', app='Store', origin='https://shop.example.org')
        for opt in [dict(chat_id='73'), dict(app='@main'), dict(origin='https://other.example.org')]:
            self.assertFalse(self.tool('miniapp_run', **(args | opt))['ok'])
        plan = self.tool('miniapp_run', **args)
        key = plan['data']['plan_id']
        self.approve(key)
        result = self.tool('miniapp_run', **args, execute=key)
        self.assertEqual(result['data']['status'], 'completed')
        self.assertNotIn('PRIVATE', str(result))
        self.assertFalse(self.tool('miniapp_run', **args, execute=key)['ok'])

    def test_money_draft(self):
        from .test_money import FROM, TO
        self.open_mcp('--allow-wallet', 'shop=' + FROM)
        draft = self.tool('wallet', wallet='shop', to=TO, grams='0.000000001')
        self.assertEqual(draft['data']['request']['messages'][0]['amount'], '1')
        self.assertFalse(draft['data']['submitted'])
        self.assertFalse(self.tool('wallet', wallet='shop', to=TO, grams='1', execute=True)['ok'])

    def test_public_tools_no_daemon(self):
        self.open_mcp('--miniapps', '--allow-wallet', 'shop=0:' + '01' * 32)
        names = {item['name'] for item in self.rpc('tools/list')['result']['tools']}
        self.assertEqual(names, {'tg_status', 'tg_accounts', 'tg_wallet', 'tg_miniapp'})
        result = self.tool('miniapp', link='t.me/ExampleBot?startapp=private_test')
        self.assertTrue(result['data']['has_start_param'])
        self.assertNotIn('private_test', str(result))
        self.assertFalse(self.tool('wallet', wallet='other', lookup='balance')['ok'])
        self.assertFalse(self.tool('wallet', wallet='shop', lookup='send')['ok'])
        self.assertEqual(self.tool('wallet', wallet='shop')['data']['address'], '0:' + '01' * 32)
        self.assertFalse(self.config.exists())

    def test_auto_view_mixed_batch(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        page = {"chat_id": CHAT, "view": "auto", "limit": 1}
        mixed = [{"id": "who", "op": "identity"}, {"id": "page", "op": "history", "args": page},
                 {"id": "ids", "op": "messages", "args": {"chat_id": CHAT, "message_ids": [42], "view": "auto"}},
                 {"id": "no", "op": "history", "args": dict(page, chat_id="73")}]
        reply = self.tool("batch", account="work", requests=mixed)
        self.assertTrue(reply["ok"], reply.get("error"))
        who, history, exact, denied = reply["data"]
        self.assertEqual(who["data"]["id"], "202")
        self.assertEqual(history["data"][0]["file"]["name"], "file-49.pdf")
        self.assertEqual(exact["data"][0]["file"]["name"], "file-42.pdf")
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertIsNone(denied["data"])

    def test_auto_view_menu_and_caption_together(self):
        self.configure()
        (self.home / "bot-menu").touch()
        self.start_server()
        self.open_mcp("--profile", "assistant", "--allow", "work:73")
        target = dict(account="work", chat_id="73", message_id=62, view="auto")
        result = self.tool("inspect", **target)
        self.assertTrue(result["ok"], result.get("error"))
        row = result["data"]
        self.assertEqual(row["buttons"][1]["label"], "خرید")
        self.assertEqual(row["buttons"][1]["custom_emoji_id"], "9007199254740994")
        span = row["entities"][0]
        self.assertEqual((span["display"], span["source"], span["custom_emoji_id"]),
                         ("👋", "caption", "9007199254740993"))
        self.assertNotIn("PRIVATE_CALLBACK", str(result))
        self.assertNotIn("FILE_FIXTURE", str(result))
        for marker in ("streams", "emoji-lookups", "writes"):
            self.assertFalse((self.home / marker).exists())

    def test_quality_inspect_menu(self):
        self.configure()
        (self.home / "bot-menu").touch()
        self.start_server()
        self.open_mcp("--profile", "assistant", "--allow", "work:73")
        target = dict(account="work", chat_id="73", message_id=62)
        brief = self.tool("inspect", **target)["data"]
        self.assertIn("buttons", brief["more"])
        self.assertNotIn("buttons", brief)
        detail = self.tool("inspect", **target, view="detail")["data"]
        self.assertEqual(detail["buttons"][1], dict(row=1, column=2, label="خرید",
                         source="inline_button", custom_emoji_id="9007199254740994"))
        self.assertNotIn("PRIVATE_CALLBACK", str(detail))
        self.assertFalse((self.home / "writes").exists())

    def test_resume_and_scoped_backfill(self):
        self.configure()
        (self.home / "emit").touch()
        server = self.start_server(events="work")
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.open_mcp("--allow", ALLOW, "--events")
        opts = dict(account="work", chat_id=CHAT, consumer="robot", timeout=3)
        first = self.tool("watch", **opts)
        cursor = first["meta"]["next_cursor"]
        (self.home / "emit").unlink()
        denied = self.tool("watch", **dict(opts, chat_id="73"), cursor=cursor)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        replay = self.tool("watch", **opts, cursor=cursor)
        self.assertEqual(replay["data"]["message"]["id"], "45")
        self.assertTrue(replay["meta"]["replayed"])
        self.assertEqual(replay["data"], self.tool("watch", **opts, cursor=cursor)["data"])
        self.assertEqual(self.tool("watch", **opts, edits=True, cursor=cursor)["error"]["code"], "INVALID_CURSOR")
        server.send_signal(signal.SIGINT)
        server.wait(timeout=TIMEOUT)
        self.start_server(events="work")
        gap = self.tool("watch", **opts, cursor=cursor)
        self.assertEqual(gap["error"]["code"], "EVENT_GAP")
        hint = gap["meta"]["recovery"]
        self.assertTrue(self.tool(hint["op"], account="work", **hint["args"])["ok"])

    def test_watch_bounded_and_scoped(self):
        self.configure()
        (self.home / "watch-events").touch()
        self.start_server(events="work")
        self.open_mcp("--allow", ALLOW, "--events")
        self.assertEqual(self.tool("watch", account="work", chat_id="73")["error"]["code"], "ACCESS_DENIED")
        for extra in ({}, {"private": True}, {"chat_id": CHAT, "limit": 2}, {"chat_id": CHAT, "timeout": 301},
                      {"chat_id": CHAT, "mentions": True, "reactions": True}):
            self.assertEqual(self.tool("watch", account="work", **extra)["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "handlers").exists())
        row = self.tool("watch", account="work", chat_id=CHAT, reactions=True, timeout=3)
        self.assertEqual(row["data"]["ref"], f"m1:202:{CHAT}:19")
        self.assertNotIn("PRIVATE", str(row))
        self.assert_handler("office remove 0")
        row = self.tool("watch", account="work", chat_id=CHAT, private=True, timeout=1)
        self.assertEqual(row["data"], {"status": "timeout", "chat_id": CHAT})

    def test_wait_scoped_event(self):
        self.configure()
        self.start_server(events="work")
        self.open_mcp("--allow", ALLOW, "--events")
        self.assertEqual(self.tool("wait", account="work", chat_id="73")["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("wait", account="work", chat_id=CHAT, timeout=301)["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "handlers").exists())
        (self.home / "emit").touch()
        result = self.tool("wait", account="work", chat_id=CHAT, timeout=3)
        self.assertEqual(result["data"]["message"]["ref"], "m1:202:" + CHAT + ":44")
        self.assertNotIn("PRIVATE", str(result))

    def begin_wait(self):
        self.configure()
        self.start_server(events="work")
        self.open_mcp("--allow", ALLOW, "--events")
        self.send_request("tools/call", name="tg_wait", arguments=dict(account="work", chat_id=CHAT, timeout=300))
        self.assert_handler("office add 1")

    def test_wait_stdio_eof(self):
        self.begin_wait()
        self.proc.stdin.close()
        self.proc.stdin = None
        self.assert_handler("office remove 0")
        self.proc.wait(timeout=5)
        # The SDK may send a final transport error for the abandoned request.
        line = self.proc.stdout.readline()
        if line:
            reply = json.loads(line)
            self.assertEqual(reply["id"], self.seq)
            self.assertEqual(reply["error"], {"code": -32000, "message": "Connection closed"})

    def test_wait_cancel(self):
        self.begin_wait()
        notice = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": self.seq}}
        self.proc.stdin.write(json.dumps(notice) + "\n")
        self.proc.stdin.flush()
        self.assert_handler("office remove 0")
        self.assertTrue(self.tool("identity", account="work")["ok"])

    def test_wait_hidden_without_opt_in(self):
        self.configure()
        self.open_mcp("--allow", ALLOW)
        self.assertNotIn("tg_wait", {r["name"] for r in self.rpc("tools/list")["result"]["tools"]})
        reply = self.rpc("tools/call", name="tg_wait", arguments=dict(account="work", chat_id=CHAT))
        self.assertEqual(reply["error"]["code"], -32602)

    def test_account_guidance_never_certifies_an_alias_locally(self):
        self.configure()
        self.open_mcp("--allow", ALLOW, "--profile", "reader")
        status = self.tool("status")["data"]
        self.assertEqual(status["auth"], "unknown")
        self.assertEqual(status.get("guidance"), {"actor": "operator", "reason": "ipc_unavailable"})
        self.start_server()
        self.assertEqual(self.tool("status")["data"]["guidance"]["reason"], "verify_with_permission")
        denied = self.tool("identity", account="home")["error"]
        self.assertEqual(denied["guidance"]["reason"], "access_denied")
        self.assertNotIn("home", str(denied))
        self.assertEqual(self.tool("identity", account="work")["data"]["id"], "202")
        self.assertEqual(self.tool("status")["data"]["auth"], "unknown")
        (self.home / "bad-identity").touch()
        self.assertEqual(self.tool("identity", account="work")["error"]["code"], "IDENTITY_UNAVAILABLE")
        self.config.write_text(self.config.read_text().replace("office", "changed"))
        self.assertEqual(self.tool("accounts")["data"], [])
        self.assertEqual(self.tool("identity", account="work")["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("status")["data"]["guidance"]["reason"], "access_denied")

    def test_stale_daemon_cannot_supply_identity_to_new_bridge(self):
        self.configure()
        self.start_server()
        self.config.write_text(self.config.read_text().replace("office", "second"))
        self.open_mcp("--allow", ALLOW)
        for result in (self.tool("identity", account="work"),
                       self.tool("batch", account="work", requests=[{"id": "who", "op": "identity"}]),
                       self.tool("batch", account="work", requests=[{"id": "who", "op": "identity"},
                           {"id": "page", "op": "history", "args": {"chat_id": CHAT, "view": "auto"}}])):
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "SESSION_CHANGED")
            self.assertIsNone(result["data"])
            self.assertNotIn("office", str(result))

    def test_bot_api_mcp_routes(self):
        self.configure()
        self.config.write_text(self.config.read_text().replace('session_name: office',
            'session_name: office, kind: bot, expected_id: 202').replace('    home: {}',
            '    home: {}\n    service: {kind: bot, protocol: botapi, expected_id: 202}'))
        (self.home / 'office-bot').touch()
        (self.home / 'fake-http').touch()
        token = self.home / 'sessions/service.bot-token'
        token.parent.mkdir()
        token.write_text('202:synthetic')
        token.chmod(0o600)
        self.invoke('--agent', '--account', 'service', 'limits-set', '--burst', '12')
        self.start_server(expected_startup=dict(home=None, work=None, service=None))
        self.open_mcp('--allow', ALLOW, '--allow', 'service:' + CHAT, '--writes', 'reviewed')
        http, native = self.tool('accounts')['data']
        self.assertEqual((http['protocol'], native['protocol']), ('botapi', 'mtproto'))
        self.assertIn('send', http['supported_operations'])
        caps = self.tool('capabilities', account='service', chat_id=CHAT)
        self.assertTrue(caps['ok'], caps)
        self.assertEqual(caps['data']['protocol'], 'botapi')
        self.assertEqual(caps['data']['capabilities']['read']['status'], 'denied')
        self.assertEqual(self.tool('chat', account='service', chat_id=CHAT)['data']['id'], CHAT)
        self.assertNotIn('history', http['supported_operations'])
        for alias in ('service', 'work'):
            self.assertEqual(self.tool('identity', account=alias)['data']['id'], '202')
        self.assertFalse(self.tool('send', account='service', chat_id='73', text='hello')['ok'])
        self.assertFalse(self.tool('identity', account='home')['ok'])
        args = dict(account='service', chat_id=CHAT, text='hello')
        result = self.tool('send', **args)
        self.assertTrue(result['ok'], result)
        key = result['data']['plan_id']
        self.approve(key)
        self.assertFalse(self.tool('send', account='work', chat_id=CHAT, text='hello', execute=key)['ok'])
        result = self.tool('send', **args, execute=key)
        self.assertTrue(result['ok'], result)
        self.assertEqual(result['data']['verification'], 'bot_api_response', result)
        self.assertEqual((self.home / 'http_calls').read_text().count('sendMessage'), 1)
        self.assertFalse((self.home / 'writes').exists())

    def test_sender_kind_mcp(self):
        self.configure()
        self.config.write_text(self.config.read_text().replace('session_name: office',
            'session_name: office, kind: bot, expected_id: 202'))
        (self.home / 'office-bot').touch()
        self.start_server()
        self.open_mcp('--allow', ALLOW, '--writes', 'preview')
        account, = self.tool('accounts')['data']
        self.assertEqual((account['kind'], account['protocol']), ('bot', 'mtproto'))
        response = self.tool('send', account='work', chat_id=CHAT, text='hello')
        self.assertTrue(response['ok'], response)
        plan = response['data']
        self.assertEqual(plan['effect']['sender_kind'], 'bot')
        self.assertFalse((self.home / 'writes').exists())

    def test_release_check_status(self):
        import time
        path = self.home / 'data/tgharness/release.json'
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_text(json.dumps({'tag': 'v99.0.1', 'checked': int(time.time())}))
        self.open_mcp('--check-updates')
        self.assertEqual(self.tool('status')['data']['update']['status'], 'available')
        self.assertEqual(self.tool('accounts')['data'], [])

    def test_modern_no_login(self):
        self.open_mcp()
        listing = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual({r["name"] for r in listing}, {"tg_status", "tg_accounts"})
        self.assertEqual(self.tool("accounts")["data"], [])
        self.assertNotIn("update", self.tool("status")["data"])
        self.assertEqual(self.tool("status")["data"]["socket"], "absent")
        self.assertEqual(self.rpc("tools/call", name="tg_raw", arguments={})["error"]["code"], -32602)
        self.assertFalse(self.config.exists())

    def test_scoped_context(self):
        self.configure()
        self.open_mcp("--allow", ALLOW)
        link = "https://t.me/example/7/42"
        args = dict(account="work", link=link, around=1)
        self.assertEqual(self.tool("accounts")["data"], [{"account": "work", "chat_ids": [CHAT], "kind": "user", "protocol": "mtproto"}])
        self.assertEqual(self.tool("context", **args)["error"]["code"], "IPC_UNAVAILABLE")
        self.assertFalse(list(self.home.rglob("*.session*")))
        cmd = ["--account", "work", "--view", "brief", "context", link, "--around", "1"]
        direct = self.invoke("--direct", *cmd)
        self.start_server()
        ipc = self.invoke(*cmd)
        result = self.tool("context", **args)
        self.assertTrue(result["ok"], result)
        for doc in (direct, ipc, result):
            self.assertEqual(doc["data"], direct["data"])
            self.assertTrue(doc["meta"]["partial"])
            self.assertEqual(doc["meta"]["account"], "work")
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(self.tool("resolve", link=link, account="work")["data"]["message_id"], "42")
        self.assertEqual(self.tool("context", link=link, account="home")["error"]["code"], "ACCESS_DENIED")
        bad = self.tool("context", account="work", link="https://t.me/channel/66")
        self.assertEqual(bad["error"]["code"], "ACCESS_DENIED")
        self.assertIsNone(bad["data"])
        self.assertNotIn("PRIVATE", str(self.tool("context", **args, extra="PRIVATE")))

    def test_token_budget_on_wire(self):
        from pathlib import Path
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        ref = dict(account="work", chat_id=CHAT)
        for invalid in ({"tokenizer": "o200k_base"}, {"max_tokens": True}, {"max_tokens": 0},
                        {"max_tokens": 200, "tokenizer": "remote"}):
            self.assertEqual(self.tool("history", **ref, **invalid)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.tool("history", account="work", chat_id="12", max_tokens=500)["error"]["code"],
                         "ACCESS_DENIED")
        result = self.tool("history", **ref, max_tokens=500, tokenizer="cl100k_base")
        if not (Path(sys.prefix) / "share/tgharness/cl100k_base.json").exists():
            self.assertEqual(result["error"]["code"], "TOKENIZER_UNAVAILABLE")
            return
        from tgharness.core.budget import encoding
        self.assertTrue(result["ok"], result)
        meta = result["meta"]
        self.assertEqual((meta["operation"], meta["tokenizer"], meta["token_scope"]),
                         ("history", "cl100k_base", "compact_envelope"))
        serialized = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(len(encoding("cl100k_base").encode_ordinary(serialized)), meta["tokens"])
        self.assertLessEqual(meta["tokens"], 500)
        self.assertTrue(meta["next_cursor"])
        next_page = self.tool("history", **ref, cursor=meta["next_cursor"], max_tokens=500)
        self.assertEqual(int(next_page["data"][0]["id"]), int(result["data"][-1]["id"]) - 1)

    def test_native_refs_scoped_and_single_download(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        acc = {"account": "work"}
        page = self.tool("history", **acc, chat_id=CHAT, refs=True, limit=10)
        self.assertTrue(page["ok"], page)
        ref = page["data"][7]["ref"]
        self.assertEqual(ref, "m1:202:-1001234567890:42:7")
        native = self.tool("inspect", **acc, chat_id=CHAT, message_id=42)
        self.assertEqual(native["data"], self.tool("inspect", **acc, ref=ref)["data"])
        self.assertEqual(self.tool("inspect", **acc, ref="t.me/example/7/42")["data"], native["data"])
        self.assertEqual(self.tool("media_info", **acc, ref=ref)["data"]["file"]["size"], 9000)
        self.assertEqual(self.tool("replies", **acc, ref=ref)["meta"]["source"]["chat_id"], CHAT)
        for op in ("inspect", "media_info", "download", "replies"):
            with self.subTest(op=op):
                for args in ({"ref": ref, "chat_id": CHAT}, {"chat_id": CHAT}, {"ref": ref, "message_id": 42}):
                    self.assertEqual(self.tool(op, **acc, **args)["error"]["code"], "INVALID_ARGUMENT")
                denied = self.tool(op, **acc, ref=ref.replace(CHAT, "12"))
                self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("download", **acc, ref="t.me/channel/66")["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("download", **acc, ref=ref, max_bytes=3)["error"]["code"], "SIZE_LIMIT")
        self.assertFalse((self.home / "streams").exists())
        saved = self.tool("download", **acc, ref=ref)
        self.assertNotIn("path", saved["data"])
        self.assertEqual(saved["data"]["size"], 9000)

    def test_short_refs_only_in_this_bridge(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        req = dict(account="work", chat_id=CHAT, short_refs=True, limit=2)
        first = self.tool("history", **req)
        self.assertTrue(first["ok"], first)
        key = first["data"][0]["ref"]
        self.assertTrue(key.startswith("msg_"))
        info = self.tool("inspect", account="work", ref=key)
        self.assertEqual(info["data"]["ref"], "m1:202:-1001234567890:49:7")
        self.assertEqual(self.tool("history", **req, max_tokens=500)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.tool("media_info", account="work", ref="msg_missing")["error"]["code"], "REF_EXPIRED")
        (self.home / "switched").touch()
        self.assertEqual(self.tool("inspect", account="work", ref=key)["error"]["code"], "REF_ACCOUNT_MISMATCH")

    def test_temporary_profile_grants_and_cli_interop(self):
        self.configure()
        self.open_mcp("--allow", ALLOW, "--manage-limits")
        pair = dict(profile="conservative", ttl="30m")
        self.assertEqual(self.tool("limits_set", account="home", **pair)["error"]["code"], "ACCESS_DENIED")
        for bad in ({"ttl": "30m"}, {"profile": "conservative"}, dict(pair, read=10),
                    dict(pair, ttl="25h"), dict(pair, no_rate_limit=True), {"clear_profile": False}):
            self.assertEqual(self.tool("limits_set", account="work", **bad)["error"]["code"], "INVALID_ARGUMENT")
        result = self.tool("limits_set", account="work", **pair)
        self.assertEqual(result["meta"]["transport"], "local")
        doc = self.invoke("--account", "work", "limits")["data"]
        self.assertEqual(doc["temporary"]["expires_at"], result["data"]["temporary"]["expires_at"])
        self.assertEqual(doc["temporary"]["profile"], "conservative")
        self.assertEqual(self.tool("limits", account="work")["data"]["effective"]["write"], 5)
        self.assertIsNone(self.tool("limits_set", account="work", clear_profile=True)["data"]["temporary"])
        self.assertEqual(self.tool("limits", account="work")["data"]["effective"]["write"], 10)

    def test_temporary_profile_requires_manage(self):
        self.configure()
        pair = dict(account="work", profile="conservative", ttl="30m")
        self.open_mcp("--allow", ALLOW)
        self.assertIn("error", self.rpc("tools/call", name="tg_limits_set", arguments=pair))

    def test_temporary_profile_requires_current_account(self):
        self.configure()
        self.open_mcp("--allow", ALLOW, "--manage-limits")
        self.assertTrue(self.tool("limits", account="work")["ok"])
        self.config.write_text(self.config.read_text().replace("office", "replaced"))
        self.assertEqual(self.tool("limits", account="work")["error"]["code"], "ACCESS_DENIED")
        for args in ({"write": 1}, {"profile": "conservative", "ttl": "1m"}):
            result = self.tool("limits_set", account="work", **args)
            self.assertFalse(result["ok"])
            self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertFalse(list(self.home.rglob("*.json")))

    def test_agent_limit_controls(self):
        self.configure()
        self.open_mcp("--allow", ALLOW, "--manage-limits")
        before = self.tool("limits", account="work")
        self.assertEqual(before["data"]["effective"]["write"], 10)
        self.assertEqual(self.tool("limits_set", account="home", write=2)["error"]["code"], "ACCESS_DENIED")
        for bad in ({"write": 0}, {"burst": True}, {"write": 4, "reset": True}, {}, {"read": "3"}):
            self.assertEqual(self.tool("limits_set", account="work", **bad)["error"]["code"], "INVALID_ARGUMENT")
        self.assertTrue(self.tool("limits_set", account="work", read=1, per_chat=1)["ok"])
        self.assertEqual(self.invoke("--account", "work", "limits")["data"]["configured"]["read"], 1)
        self.start_server()
        self.assertTrue(self.tool("history", account="work", chat_id=CHAT)["ok"])
        self.assertEqual(self.tool("history", account="work", chat_id=CHAT)["error"]["code"], "LOCAL_RATE_LIMIT")
        self.assertEqual(self.tool("limits_set", account="work", reset=True)["data"]["remaining"]["read"], 29)

    def test_shared_limits_and_explicit_bypass(self):
        from tgharness.core import limits
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        ref = dict(account="work", chat_id=CHAT)
        limits.configure(self.home / "sessions" / "office.session", {"read": 1})
        self.assertNotIn("tg_limits_set", {t["name"] for t in self.rpc("tools/list")["result"]["tools"]})
        self.invoke("--account", "work", "history", CHAT)
        error = self.tool("history", **ref)["error"]
        self.assertEqual(error["code"], "LOCAL_RATE_LIMIT")
        self.assertTrue(self.tool("history", **ref, no_rate_limit=True)["ok"])
        self.assertEqual(self.tool("history", **ref, no_rate_limit="true")["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.tool("history", **ref, no_rate_limit=False)["error"]["code"], "LOCAL_RATE_LIMIT")
        self.assertEqual(self.tool("history", account="work", chat_id="12", no_rate_limit=True)["error"]["code"],
                         "ACCESS_DENIED")

    def test_scoped_reads(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "work:12", "--allow", "home:*")
        account = {"account": "work"}
        ref = dict(account, chat_id=CHAT)
        for name in ("dialogs", "unread"):
            result = self.tool(name, **account)
            self.assertEqual([row["id"] for row in result["data"]], ["12"])
            self.assertNotIn("folders", result["meta"])
        for name, extra in [("topics", {}), ("thread", {"topic_id": 7}), ("replies", {"message_id": 42}),
                            ("mentions", {}), ("pinned", {}), ("search", {"query": "test"}),
                            ("media_info", {"message_id": 42}), ("album", {"message_id": 42}),
                            ("probe_message", {"message_id": 42}), ("chat", {}),
                            ("messages", {"message_ids": [42, 43]})]:
            with self.subTest(tool=name):
                doc = self.tool(name, **ref, **extra)
                self.assertTrue(doc["ok"] and doc["data"], doc)
                self.assertNotIn("PRIVATE_FIXTURE", str(doc))
                self.assertNotIn("FILE_FIXTURE", str(doc))
        self.assertEqual(self.tool("identity", **account)["data"]["id"], "202")
        first = self.tool("history", **ref, limit=2)
        self.assertEqual([row["id"] for row in first["data"]], ["49", "48"])
        second = self.tool("history", **ref, cursor=first["meta"]["next_cursor"], limit=1)
        self.assertEqual(second["data"][0]["id"], "47")
        rich = self.tool("context", **account, view="detail", link="https://t.me/example/60")
        self.assertIn("برنامه", rich["data"]["target"]["text"])
        self.assertTrue(rich["data"]["target"]["rich_message"]["rtl"])
        self.assertEqual(self.tool("search_global", **account, query="report", scope="main")["error"]["code"],
                         "ACCESS_DENIED")
        self.assertTrue(self.tool("search_global", account="home", query="report", scope="all")["ok"])
        for x in (0, 101, True, "20", 1.0):
            self.assertEqual(self.tool("history", **ref, limit=x)["error"]["code"], "INVALID_ARGUMENT")
        for name in ("search", "history"):
            result = self.tool(name, **account, chat_id="13")
            self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "writes").exists())

    def test_full_access_generated_config(self):
        self.configure()
        self.start_server()
        cmd = ("account", "permissions", "work")
        data = self.invoke(*cmd, "--full")["data"]
        server = data["mcpServers"]["tgharness-work"]
        self.assertEqual(server["args"][0], "mcp")
        self.open_mcp(*server["args"][1:])
        ref = dict(account="work", chat_id=CHAT, text="hello")
        self.assertFalse(self.tool("send", **dict(ref, account="home"))["ok"])
        self.assertEqual(self.tool("send", **ref)["data"]["status"], "verified")
        self.invoke(*cmd, "--off")
        self.assertFalse(self.tool("send", **ref)["ok"])
        self.assertFalse(self.tool("login", account="work")["ok"])
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_delegated_writes_and_login(self):
        self.configure()
        self.config.write_text(self.config.read_text().replace("session_name: office",
            "session_name: office, expected_id: 202, agent_writes: true, agent_login: true"))
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "auto", "--allow-login", "work")
        self.assertEqual(self.tool("login", account="work")["data"]["id"], "202")
        self.assertFalse(self.tool("login", account="work", code="fake")["ok"])
        self.assertFalse(self.tool("login", account="home")["ok"])
        ref = dict(account="work", chat_id=CHAT, text="hello")
        self.assertFalse(self.tool("send", **dict(ref, chat_id="42"))["ok"])
        self.assertEqual(self.tool("send", **ref, dry_run=True)["data"]["status"], "pending")
        self.assertFalse((self.home / "writes").exists())
        res = self.tool("send", **ref)
        self.assertEqual(res["data"]["status"], "verified", res)
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_delegated_host_alone_cannot_grant(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "auto", "--allow-login", "work")
        self.assertFalse(self.tool("login", account="work")["ok"])
        self.assertFalse(self.tool("send", account="work", chat_id=CHAT, text="hello")["ok"])
        self.assertFalse((self.home / "writes").exists())

    def test_delegated_receipt_and_revocation(self):
        self.configure()
        original = self.config.read_text()
        self.config.write_text(original.replace("session_name: office",
            "session_name: office, expected_id: 202, agent_writes: true"))
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "auto")
        ref = dict(account="work", chat_id=CHAT)
        self.assertFalse(self.tool("send", **ref, text="hi", execute="f" * 32)["ok"])
        action = self.tool("send", **ref, text="lost")["error"]["suggested_action"]
        self.assertEqual(action["op"], "receipt")
        self.assertEqual(self.tool("receipt", **action["input"])["data"]["status"], "outcome_unknown")
        self.config.write_text(original)
        self.assertFalse(self.tool("send", **ref, text="hello")["ok"])
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_preview_only(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "preview")
        ref = dict(account="work", chat_id=CHAT, text="خط ۱\nخط ۲\n")
        result = self.tool("send", **ref)
        self.assertEqual(result["data"]["status"], "pending")
        self.assertEqual(result["data"]["effect"]["text"], ref["text"])
        self.assertFalse(self.tool("send", **ref, execute=result["data"]["plan_id"])["ok"])
        self.assertFalse(self.tool("upload", account="work", chat_id=CHAT, file="../test.yaml")["ok"])
        self.assertFalse((self.home / "writes").exists())

    def test_suggested_receipt_respects_connection_scope(self):
        self.configure()
        # Two preview/execute pairs must fit even without a refill between connections.
        self.invoke("--account", "work", "limits-set", "--burst", "4")
        self.start_server()
        ref = dict(account="work", chat_id=CHAT)
        for enabled in (False, True):
            tools = "tg_send,tg_receipt" if enabled else "tg_send"
            self.open_mcp("--allow", ALLOW, "--writes", "reviewed", "--tools", tools)
            key = self.tool("send", **ref, text="lost")["data"]["plan_id"]
            self.approve(key)
            error = self.tool("send", **ref, text="lost", execute=key)["error"]
            self.assertEqual(error["code"], "OUTCOME_UNKNOWN")
            action = error["suggested_action"]
            if enabled:
                self.assertEqual(action, {"op": "receipt", "input": dict(ref, plan_id=key)})
                receipt = self.tool(action["op"], **action["input"])
                self.assertEqual(receipt["data"]["status"], "outcome_unknown")
            else:
                self.assertEqual(action, {"op": "stop"})
            self.close_mcp()
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 2)

    def test_suggested_page_fix_and_stop(self):
        self.configure()
        self.invoke("--account", "work", "limits-set", "--read", "1")
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        denial = self.tool("history", account="work", chat_id="73")["error"]
        self.assertEqual(denial["suggested_action"], {"op": "stop"})
        failed = self.tool("dialogs", account="work", scan_limit=300)
        action = failed["error"]["suggested_action"]
        self.assertEqual(action, {"op": "dialogs", "patch": {"scan_limit": 100}})
        self.assertTrue(self.tool(action["op"], account="work", **action["patch"])["ok"])

    def test_reviewed_once(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        ref = dict(account="work", chat_id=CHAT)
        (self.home / "outbox").mkdir()
        (self.home / "outbox" / "report.pdf").write_bytes(b"original")
        for op, data in [("send", dict(text="سلام", reply_to_message_id=42, topic=7)),
                         ("upload", dict(file="report.pdf", caption="گزارش"))]:
            plan = self.tool(op, **ref, **data)["data"]["plan_id"]
            denied = self.tool(op, **ref, **data, execute=plan)
            self.assertEqual(denied["error"]["code"], "APPROVAL_REQUIRED")
            self.approve(plan)
            changed = dict(data, disable_notification=True)
            self.assertEqual(self.tool(op, **ref, **changed, execute=plan)["error"]["code"], "SCOPE_CHANGED")
            result = self.tool(op, **ref, **data, execute=plan)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["data"]["status"], "verified")
            self.assertEqual(self.tool("receipt", **ref, plan_id=plan)["data"]["status"], "verified")
            self.assertFalse(self.tool(op, **ref, **data, execute=plan)["ok"])
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 2)
        self.assertFalse(self.tool("receipt", **ref, plan_id="a" * 32)["ok"])
        self.assertFalse(self.tool("send", account="work", chat_id="12", text="no")["ok"])

    def test_bounded_download(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        ref = dict(account="work", chat_id=CHAT, message_id=42)
        for extra in ({"max_bytes": 1048577}, {"file_name": "../bad"}):
            self.assertFalse(self.tool("download", **ref, **extra)["ok"])
        self.assertEqual(self.tool("download", **dict(ref, message_id=54))["error"]["code"], "PROTECTED_MEDIA")
        self.assertFalse((self.home / "streams").exists())
        self.assertEqual(self.tool("download", **ref, max_bytes=3)["error"]["code"], "SIZE_LIMIT")
        album = self.tool("download_album", **ref)
        self.assertTrue(album["ok"], album)
        self.assertNotIn(str(self.home), str(album))
        self.assertEqual(len(album["data"]["files"]), 2)
        for item in album["data"]["files"]:
            self.assertEqual((self.home / "downloads" / item["name"]).read_bytes(), bytes([int(item["message_id"])]) * 9000)
        self.assertEqual(self.tool("download", **ref)["error"]["code"], "FILE_EXISTS")
        self.assertEqual(self.tool("download", **dict(ref, message_id=49))["data"]["size"], 9000)

    def test_profile_minimal_over_stdio(self):
        self.configure()
        self.start_server()
        self.open_mcp("--profile", "minimal", "--allow", ALLOW, "--writes", "reviewed",
                      "--download-mib", "1", "--manage-limits")
        names = [tool["name"] for tool in self.rpc("tools/list")["result"]["tools"]]
        self.assertEqual(names, ["tg_status", "tg_accounts", "tg_resolve", "tg_inspect", "tg_context", "tg_history"])
        status = self.tool("status")["data"]
        self.assertEqual((status["profile"], status["writes"]), ("minimal", "off"))
        for op in ("send", "limits_set", "download", "emoji", "batch", "dialogs"):
            self.assertIn("error", self.rpc("tools/call", name="tg_" + op, arguments={}))
        args = dict(chat_id=CHAT, limit=1)
        self.assertFalse(self.tool("history", account="home", **args)["ok"])
        page = self.tool("history", account="work", short_refs=True, **args)
        inspected = self.tool("inspect", account="work", ref=page["data"][0]["ref"])
        self.assertEqual(inspected["data"]["id"], "49")
        self.assertFalse((self.home / "writes").exists())
        self.assertFalse((self.home / "streams").exists())

    def test_profile_reader_batch_and_links_cannot_recover_hidden_tools(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--profile", "reader", "--writes", "preview", "--tools",
                      "tg_inbox,tg_batch,tg_send,tg_resolve,tg_inspect")
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual({t["name"] for t in tools}, {"tg_accounts", "tg_status", "tg_batch", "tg_resolve", "tg_inspect"})
        self.assertIn("error", self.rpc("tools/call", name="tg_inbox", arguments={"account": "work"}))
        rows = [{"op": "resolve", "args": {"link": "t.me/c/1234567890/7/42"}, "id": "link"},
                {"op": "inbox", "id": "hidden"}, {"op": "history", "id": "filtered", "args": {"chat_id": CHAT}}]
        link, hidden, filtered = self.tool("batch", account="work", requests=rows)["data"]
        self.assertEqual([action["op"] for action in link["data"]["actions"]], ["inspect"])
        for denied in (hidden, filtered):
            self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "writes").exists())

    @unittest.skipUnless(importlib.util.find_spec("rlottie_python") and importlib.util.find_spec("PIL"),
                         "install frames extra")
    def test_profile_assistant_custom_emoji_images_without_write_grant(self):
        import base64
        from io import BytesIO
        from PIL import Image
        from .test_frames import sticker
        from .test_send_media import sample
        self.configure()
        sticker(self.home)
        (self.home / "emoji.webp").write_bytes(sample("webp"))
        self.start_server()
        self.open_mcp("--profile", "assistant", "--allow", ALLOW, "--download-mib", "1")
        args = dict(account="work", chat_id=CHAT, message_id=62)
        self.assertIn("error", self.rpc("tools/call", name="tg_react", arguments=args))
        args["emoji_id"] = self.tool("reactions", **args)["data"]["custom_emoji"][0]["id"]
        still = self.rpc("tools/call", name="tg_emoji", arguments=args)["result"]["content"][1]
        self.assertEqual(still["mimeType"], "image/webp")
        self.assertEqual(base64.b64decode(still["data"], validate=True), sample("webp"))
        (self.home / "no-thumb").touch()
        args.update(frames=3, allow_original=True)
        result = self.rpc("tools/call", name="tg_media_preview", arguments=args)["result"]
        data = result["structuredContent"]["data"]
        self.assertEqual(data["emoji_id"], args["emoji_id"])
        self.assertEqual([frame["time_ms"] for frame in data["items"]], [0, 67, 133])
        frame = result["content"][1]
        self.assertEqual(frame["mimeType"], "image/jpeg")
        with Image.open(BytesIO(base64.b64decode(frame["data"], validate=True))) as sheet:
            for i, x in enumerate((54, 112, 170)):
                red, green, _ = sheet.getpixel((224 * i + x, 124))
                self.assertTrue(red > 210 and green < 40)
                self.assertGreater(sheet.getpixel((224 * i + (170 if not i else 54), 124))[1], 210)
        self.assertFalse((self.home / "writes").exists())
        self.assertFalse(list((self.home / "downloads").iterdir()))

    def test_minimal_tools_and_budget(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", "work:*", "--tools", "tg_history,tg_context")
        names = {t["name"] for t in self.rpc("tools/list")["result"]["tools"]}
        self.assertEqual(names, {"tg_history", "tg_context", "tg_accounts", "tg_status"})
        self.assertIn("error", self.rpc("tools/call", name="tg_search", arguments={}))
        big = self.rpc("tools/call", name="tg_history", arguments={"account": "work", "chat_id": "70000",
                                                                  "max_bytes": 80000})["result"]
        self.assertEqual(len(big["structuredContent"]["data"][0]["text"]), 70000)
        self.assertLess(len(big["content"][0]["text"]), 4096)
        self.assertIn("structuredContent", big["content"][0]["text"])


    def test_batch_enforces_selected_tools_and_chats(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--tools", "tg_batch,tg_history,tg_inspect")
        page = self.tool("history", account="work", chat_id=CHAT, limit=1, short_refs=True)
        ref = page["data"][0]["ref"]
        rows = [{"id": "one", "op": "inspect", "args": {"ref": ref}},
                {"id": "hidden", "op": "identity"},
                {"id": "wrong", "op": "history", "args": {"chat_id": "123"}},
                {"id": "bad", "op": "history", "args": {"chat_id": CHAT, "no_rate_limit": True}},
                {"id": "two", "op": "history", "args": {"chat_id": CHAT, "limit": 1}}]
        reply = self.tool("batch", account="work", requests=rows)
        self.assertTrue(reply["ok"] and reply["meta"]["partial"])
        self.assertEqual([r["id"] for r in reply["data"]], [r["id"] for r in rows])
        self.assertEqual([(r["error"] or {}).get("code") for r in reply["data"]],
                         [None, "ACCESS_DENIED", "ACCESS_DENIED", "INVALID_ARGUMENT", None])
        self.assertEqual(reply["data"][0]["data"]["id"], "49")
        self.assertEqual(reply["data"][4]["data"][0]["id"], "49")
        self.assertFalse(self.tool("batch", account="home", requests=rows)["ok"])
        self.assertFalse(self.tool("batch", account="work", requests=rows, no_rate_limit=True)["ok"])
        self.assertFalse(self.tool("batch", account="work", requests=[rows[0]]*9)["ok"])
        self.assertFalse((self.home / "writes").exists())

    def test_checkpoint_scope_cli_and_mcp(self):
        from tgharness.core import limits
        self.configure()
        limits.configure(self.home / "sessions" / "office.session", {"burst": 12})
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--checkpoints")
        params = dict(account="work", chat_id=CHAT, consumer="cron")
        first = self.tool("changes", **params, since_last=True, backfill=2)
        self.assertTrue(first["ok"], first)
        ack = first["meta"]["ack"]
        ledger = self.home / "sessions" / ".tgharness-checkpoints" / "streams.json"
        before = ledger.read_bytes()
        denied = self.tool("changes", **dict(params, chat_id="1"), ack=ack)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(ledger.read_bytes(), before)
        replay = self.invoke("--agent", "--json", "--account", "work", "changes", CHAT, "--consumer", "cron", "--since-last")
        self.assertEqual(replay["data"], first["data"])
        self.assertEqual(self.tool("changes", **params, ack=ack)["meta"]["committed"], "49")
        self.assertNotIn("streams", self.tool("changes", **params, status=True)["meta"])
        self.assertFalse((self.home / "writes").exists())

    def test_changes_default_portable_only(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--tools", "tg_changes")
        params = dict(account="work", chat_id=CHAT, consumer="daily")
        for invalid in (dict(since_last=True, from_now=True), dict(ack="a"*32),
                        dict(cursor="bad", from_now=True, backfill=1)):
            result = self.tool("changes", **params, **invalid)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        initial = self.tool("changes", **params, from_now=True)
        self.assertTrue(initial["ok"], initial)
        (self.home / "new-arrivals").touch()
        page = self.tool("changes", **params, cursor=initial["meta"]["next_cursor"])
        self.assertEqual([x["id"] for x in page["data"]], ["50", "51"])
        self.assertFalse((self.home / "sessions" / ".tgharness-checkpoints").exists())

    def test_read_recovery_on_fixed_catalog(self):
        from tgharness.core import limits
        self.configure()
        (self.home / "review-window").touch()
        limits.configure(self.home / "sessions" / "office.session", {"burst": 12})
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--checkpoints", "--tools", "tg_changes,tg_inspect,tg_history")
        tools = self.rpc("tools/list")["result"]["tools"]
        chat = dict(account="work", chat_id=CHAT)
        stream = dict(**chat, consumer="monitor", recheck=3)
        first = self.tool("changes", **stream, since_last=True, backfill=3)
        self.assertTrue(first["ok"], first)
        self.assertTrue(self.tool("changes", **stream, ack=first["meta"]["ack"])["ok"])
        (self.home / "edited").touch()
        page = self.tool("changes", **stream, since_last=True)
        self.assertEqual(page["data"], [])
        notice, = page["meta"]["updates"]
        self.assertEqual(notice["type"], "edited")
        self.assertNotIn("PRIVATE_EDIT", str(page))
        current = self.tool("inspect", account="work", ref=notice["ref"])
        self.assertEqual(current["data"]["caption"], "PRIVATE_EDIT")
        self.assertTrue(self.tool("changes", **stream, ack=page["meta"]["ack"])["ok"])
        # A consumer can lose its prior rows while the checkpoint survives.
        quiet = self.tool("changes", **stream, since_last=True)
        self.assertEqual((quiet["data"], quiet["meta"]["updates"]), ([], []))
        window = self.tool("history", **chat, limit=3)
        self.assertEqual([m["id"] for m in window["data"]], ["49", "48", "47"])
        self.assertEqual(window["data"][-1]["caption"], current["data"]["caption"])
        self.assertEqual(tools, self.rpc("tools/list")["result"]["tools"])
        guide = next(t["description"] for t in tools if t["name"] == "tg_changes")
        for term in ("coverage.checked", "tg_inspect", "tg_history"):
            self.assertIn(term, guide)

    def test_recheck_mcp_opt_in_and_rate_budget(self):
        from tgharness.core import limits
        self.configure()
        (self.home / "review-window").touch()
        session = self.home / "sessions" / "office.session"
        limits.configure(session, {"burst": 12})
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--checkpoints", "--tools", "tg_changes")
        tools = self.rpc("tools/list")["result"]["tools"]
        guide = next(t["description"] for t in tools if t["name"] == "tg_changes")
        self.assertNotIn("tg_dialogs", str(tools))
        self.assertNotIn("tg_resolve", str(tools))
        self.assertNotIn("tg_inspect", guide)
        self.assertNotIn("tg_history", guide)
        params = dict(account="work", chat_id=CHAT, consumer="monitor", recheck=3)
        self.assertFalse(self.tool("changes", **params, from_now=True)["ok"])
        first = self.tool("changes", **params, since_last=True, from_now=True)
        self.assertTrue(first["ok"], first)
        self.assertTrue(self.tool("changes", **params, ack=first["meta"]["ack"])["ok"])
        before = limits.status(session)["remaining"]["read"]
        (self.home / "edited").touch()
        report = self.tool("changes", **params, since_last=True)
        self.assertEqual(report["meta"]["updates"][0]["type"], "edited")
        self.assertEqual(before - limits.status(session)["remaining"]["read"], 3)
        self.assertNotIn("PRIVATE_EDIT", str(report))
        denied = self.tool("changes", **dict(params, chat_id="2"), since_last=True)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertEqual((self.home / "review-reads").read_text(), "47 48 49\n")

    def test_inbox_grants_precede_history_ranking_and_paging(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", "work:11", "--allow", "work:12", "--tools", "tg_inbox,tg_batch")
        first = self.tool("inbox", account="work", limit=1)
        self.assertTrue(first["ok"], first)
        self.assertNotIn("team", str(first))
        self.assertNotIn("PRIVATE_PARENT", str(first))
        self.assertEqual(first["data"][0]["chat"]["id"], "11")
        self.assertFalse(first["meta"]["partial"])
        second = self.tool("inbox", account="work", cursor=first["meta"]["next_cursor"])
        self.assertEqual([d["chat"]["id"] for d in second["data"]], ["12"])
        batch = self.tool("batch", account="work", requests=[{"op": "inbox", "id": "triage"}])
        self.assertEqual([d["chat"]["id"] for d in batch["data"][0]["data"]], ["11", "12"])
        self.assertFalse(self.tool("inbox", account="home")["ok"])
        self.assertFalse(self.tool("inbox", account="work", rpc_limit=9)["ok"])
        self.assertFalse(self.tool("inbox", account="work", _allowed=["*"])["ok"])
        self.assertEqual((self.home / "inbox-calls").read_text().splitlines(), ["dialogs 0 30"]*3)

    def test_inbox_same_projection_direct_and_mcp(self):
        self.configure()
        flags = ("--agent", "--json", "--account", "work", "--view", "detail", "inbox")
        direct = self.invoke(*flags)["data"]
        self.start_server()
        self.open_mcp("--allow", "work:-7", "--tools", "tg_inbox")
        reply = self.tool("inbox", account="work", view="detail")
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(reply["data"], direct[:1])
        self.assertEqual(reply["data"][0]["earlier"][0]["reply_to"], "40")
        for hidden in ("user11", "PRIVATE_PARENT", "user12", "access_hash"):
            self.assertNotIn(hidden, str(reply))
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_mcp_reaction_checks_menu_and_success(self):
        self.configure()
        self.invoke("--account", "work", "limits-set", "--burst", "12", "--read", "100")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed", "--tools", "tg_inspect,tg_reactions,tg_react,tg_receipt")
        target = dict(account="work", chat_id=CHAT, message_id=62)
        v = self.tool("reactions", **target, with_version=True)["data"]["target_version"]
        args = dict(target, mode="set", reaction="🔥", expect_version=v)
        (self.home / "bot-menu").touch()
        self.assertEqual(self.tool("react", **args)["error"]["code"], "TARGET_CHANGED")
        fresh = self.tool("inspect", **target, with_version=True)["data"]
        self.assertNotEqual(fresh["target_version"], v)
        self.assertNotIn("PRIVATE_CALLBACK", str(fresh))
        args["expect_version"] = fresh["target_version"]
        key = self.tool("react", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(key)
        self.assertEqual(self.tool("react", **args, execute=key)["data"]["status"], "verified")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_focus_native_ref_and_scoped_mcp_batch(self):
        self.configure()
        self.invoke("--account", "work", "limits-set", "--read", "90", "--burst", "12")
        (self.home / "bundle").touch()
        trace = self.home / "trace-context"
        trace.touch()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--tools", "tg_context,tg_batch")
        args = dict(link=f"m1:202:{CHAT}:42:7", focus="auto", view="auto")
        single = self.tool("context", account="work", **args)
        self.assertTrue(single["ok"], single.get("error"))
        self.assertEqual(single["data"]["target"]["id"], "42")
        self.assertEqual(single["data"]["album"]["message_ids"], ["42", "43", "45"])
        result = self.tool("batch", account="work", requests=[dict(id="x", op="context", args=args)])
        self.assertEqual(result["data"][0]["data"], single["data"])
        self.assertEqual(trace.read_text().splitlines(), ["42", "38", "window:18", "topic:7"] * 2)
        trace.write_text("")
        for link, error in [("m1:202:73:42", "ACCESS_DENIED"), (f"m1:101:{CHAT}:42:7", "REF_ACCOUNT_MISMATCH"),
                            ("t.me/channel/66?comment=42", "ACCESS_DENIED"), (f"m1:202:{CHAT}:42:8", "TOPIC_MISMATCH")]:
            failed = self.tool("context", account="work", focus="auto", link=link)
            self.assertEqual(failed["error"]["code"], error)
            self.assertIsNone(failed["data"])
        self.assertEqual(trace.read_text().splitlines(), ["42"])
        self.assertFalse((self.home / "streams").exists())

    def test_bundle_grants_and_batch(self):
        self.configure()
        (self.home / "bundle").touch()
        url = "https://t.me/example/7/42"
        direct = self.invoke("--direct", "--account", "work", "context", url, "--bundle")["data"]
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--tools", "tg_context,tg_batch")
        args = {"link": url, "bundle": True}
        result = self.tool("context", account="work", **args)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"], direct)
        batch = self.tool("batch", account="work", requests=[{"id": "one", "op": "context", "args": args}])
        self.assertEqual(batch["data"][0]["data"], direct)
        denied = self.tool("context", account="work", link="https://t.me/channel/66", bundle=True)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertIsNone(denied["data"])
        self.assertFalse((self.home / "streams").exists())

    def test_search_window_grants_and_shortcuts(self):
        self.configure()
        (self.home / "persian-search").touch()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "home:*")
        args = dict(account="work", chat_id=CHAT, query="میکنم", local=True, scan_limit=5)
        result = self.tool("search", **args, refs=True)
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["id"] for r in result["data"]], ["49", "47", "45"])
        self.assertEqual(result["data"][2]["caption"], "ميكنم")
        self.assertEqual(self.tool("search", **dict(args, chat_id="11"))["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("search_global", account="work", scope="all", query="report", refs=True)
                         ["error"]["code"], "ACCESS_DENIED")
        item = {"id": "fa", "op": "search", "args": {k: v for k, v in args.items() if k != "account"}}
        item["args"]["refs"] = True
        batch = self.tool("batch", account="work", requests=[item])
        self.assertEqual(batch["data"][0]["data"], result["data"])
        short = self.tool("search", **args, short_refs=True)
        self.assertTrue(short["ok"], short)
        ref = short["data"][0]["ref"]
        self.assertTrue(ref.startswith("msg_"))
        self.assertEqual(self.tool("inspect", account="work", ref=ref)["data"]["id"], "49")
        bad = self.tool("search", **args, short_refs=True, max_tokens=450)
        self.assertEqual(bad["error"]["code"], "INVALID_ARGUMENT")

    def test_sparse_search_and_thread_on_wire(self):
        self.configure()
        (self.home / "sparse-page").touch()
        self.start_server()
        self.open_mcp("--allow", "work:*")
        for op, args in (("search_global", dict(query="report", scope="main")),
                         ("thread", dict(chat_id=CHAT, topic_id=7))):
            with self.subTest(op=op):
                first = self.tool(op, account="work", **args, limit=2)
                self.assertTrue(first["meta"]["partial"], first)
                cursor = first["meta"]["next_cursor"]
                self.assertTrue(cursor, first)
                last = self.tool(op, account="work", **args, limit=2, cursor=cursor)
                self.assertEqual([m["id"] for m in first["data"] + last["data"]], ["44", "43", "40", "39"])
                self.assertIsNone(last["meta"]["next_cursor"])

    def test_search_global_budget_on_wire(self):
        from tgharness.core.budget import ROOT, encoding
        self.configure()
        self.start_server()
        self.open_mcp("--allow", "work:*")
        args = dict(account="work", query="report", scope="all", refs=True, explain=True, view="detail")
        result = self.tool("search_global", **args, max_tokens=560, tokenizer="cl100k_base")
        if not (ROOT / "cl100k_base.json").exists():
            self.assertEqual(result["error"]["code"], "TOKENIZER_UNAVAILABLE")
            return
        self.assertTrue(result["ok"], result)
        meta = result["meta"]
        self.assertEqual(meta["operation"], "search_global")
        payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
        self.assertEqual(meta["tokens"], len(encoding("cl100k_base").encode_ordinary(payload)))
        self.assertLessEqual(meta["tokens"], 560)
        self.assertTrue(meta["truncated"], meta)
        self.assertNotIn("archive_test", payload)
        self.assertEqual(list(meta["chats"]), [CHAT])
        rest = self.tool("search_global", **args, cursor=meta["next_cursor"], max_tokens=1300)
        self.assertTrue(rest["ok"], rest)
        self.assertEqual(rest["data"][0]["ref"], "m1:202:-1001234567891:42:7")

    def test_near_local_topic_grants_and_batch(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW)
        args = dict(chat_id=CHAT, query="میکنم", near=42, local=True, before=2, after=2, topic=7)
        for override in [dict(before=50), dict(after=-1), dict(local=False), dict(scan_limit=4),
                         dict(before=0, after=0), dict(since="2025-01-01"), dict(near=0)]:
            bad = self.tool("search", account="work", **{**args, **override})
            self.assertEqual(bad["error"]["code"], "INVALID_ARGUMENT")
        denied = self.tool("search", account="work", **dict(args, chat_id="11"))
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "near-reads").exists())
        result = self.tool("search", account="work", **args)
        self.assertTrue(result["ok"], result)
        self.assertEqual([r["id"] for r in result["data"]], ["68"])
        item = {"id": "near", "op": "search", "args": args}
        batch = self.tool("batch", account="work", requests=[item])
        self.assertEqual(batch["data"][0]["data"], result["data"])
        mismatch = self.tool("search", account="work", **dict(args, topic=9))
        self.assertEqual(mismatch["error"]["code"], "TOPIC_MISMATCH")

    def test_link_actions_follow_grants_and_enabled_tools(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "home:-1001111111111", "--tools", "tg_resolve,tg_inspect,tg_batch")
        url = "t.me/c/1234567890/7/42"
        result = self.tool("resolve", account="work", link=url)["data"]
        self.assertEqual(result.get("actions"), [{"op": "inspect", "args": {"chat_id": CHAT, "message_id": 42}}])
        action = result["actions"][0]
        self.assertEqual(self.tool(action["op"], account="work", **action["args"])["data"]["id"], "42")
        row = {"id": "routing", "op": "resolve", "args": {"link": url}}
        batch = self.tool("batch", account="work", requests=[row])
        self.assertEqual(batch["data"][0]["data"], result)
        (self.home / "audit-link").touch()
        for alias in ("work", "home"):
            for op, key in [("resolve", "link"), ("inspect", "ref")]:
                err = self.tool(op, account=alias, **{key: "t.me/c/1111111111/66?comment=43"})
                self.assertEqual(err["error"]["code"], "ACCESS_DENIED")
                self.assertIsNone(err["data"])
        self.assertFalse((self.home / "read-comment").exists())

    def test_comment_actions_are_executable_with_both_grants(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "work:-1001111111111")
        route = self.tool("resolve", link="t.me/channel/66?comment=43", account="work")["data"]
        self.assertEqual(route["kind"], "comment")
        for action in route["actions"]:
            result = self.tool(action["op"], account="work", **action["args"])
            self.assertTrue(result["ok"], result)
        self.assertFalse((self.home / "writes").exists())
        self.assertFalse((self.home / "streams").exists())

    def test_permissions_and_members_use_only_granted_peers(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "work:73")
        for op in ("profile", "permissions", "members"):
            denied = self.tool(op, account="work", chat_id="-77")
            self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "roster").exists())
        rows = [{"op": op, "id": op, "args": {"chat_id": "73" if op == "profile" else CHAT}}
                for op in ("profile", "permissions", "members")]
        rows[-1]["args"]["limit"] = 1
        result = self.tool("batch", account="work", requests=rows)
        self.assertNotIn("PRIVATE", str(result))
        for request, item in zip(rows, result["data"], strict=True):
            self.assertTrue(item["ok"], item)
            single = self.tool(request["op"], account="work", **request["args"])
            self.assertEqual(item["data"], single["data"])
        self.assertTrue(single["meta"]["has_more"])
        self.assertFalse((self.home / "writes").exists())

    def test_rich_reviewed(self):
        from .test_rich_send import BODY
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, rich_message=BODY, topic=7,
                    reply_to_message_id=42, disable_notification=True)
        denied = self.tool("send_rich", **dict(args, chat_id="13"))
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        plan = self.tool("send_rich", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(plan)
        result = self.tool("send_rich", **args, execute=plan)
        self.assertEqual(result["data"]["verification"], "native_rich_blocks")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["native"])

    def test_media_reviewed(self):
        from .test_send_media import sample
        self.configure()
        (self.home / "outbox").mkdir()
        (self.home / "outbox" / "p.png").write_bytes(sample("png"))
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, media_type="photo", file="p.png", caption="hello",
                    topic=7, reply_to_message_id=42, disable_notification=True)
        denied = self.tool("send_media", **dict(args, chat_id="13"))
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        key = self.tool("send_media", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(key)
        result = self.tool("send_media", **args, execute=key)
        self.assertEqual(result["data"]["verification"], "media_metadata")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["photo"])

    def test_album_reviewed(self):
        from .test_send_album import stage, ITEMS
        self.configure()
        stage(self.home)
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, items=ITEMS, topic=7, reply_to_message_id=42, disable_notification=True)
        denied = self.tool("send_album", **dict(args, chat_id="13"))
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        key = self.tool("send_album", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "uploads").exists())
        self.approve(key)
        result = self.tool("send_album", **args, execute=key)
        self.assertEqual(result["data"]["verification"], "album_metadata")
        receipt = self.tool("receipt", account="work", chat_id=CHAT, plan_id=key)
        self.assertEqual(receipt["data"]["items"], result["data"]["items"])
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["album"])

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "install the preview extra")
    def test_media_preview_inline_and_granted(self):
        import base64
        from io import BytesIO
        from PIL import Image
        from .test_preview import photos
        self.configure()
        photos(self.home)
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        opts = dict(account="work", ref=f"m1:202:{CHAT}:42:7", album=True)
        for extra, reason in ((dict(ref="m1:202:12:42"), "ACCESS_DENIED"),
                              (dict(max_bytes=1048577), "INVALID_ARGUMENT"),
                              (dict(allow_original="true"), "INVALID_ARGUMENT")):
            error = self.tool("media_preview", **dict(opts, **extra))["error"]
            self.assertEqual(error["code"], reason)
        self.assertFalse((self.home / "streams").exists())
        result = self.rpc("tools/call", name="tg_media_preview", arguments=opts)["result"]
        data = result["structuredContent"]["data"]
        self.assertNotIn("_image", data)
        self.assertNotIn("path", data)
        self.assertEqual(data["items"][1]["ref"], f"m1:202:{CHAT}:44:7")
        text, image = result["content"]
        self.assertNotIn(image["data"], text["text"])
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/jpeg"))
        encoded = base64.b64decode(image["data"], validate=True)
        self.assertEqual(len(encoded), data["size"])
        self.assertLessEqual(len(encoded), 256 * 1024)
        with Image.open(BytesIO(encoded)) as im:
            self.assertGreater(im.getpixel((336, 112))[1], 235)
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["42 m", "44 m", "47 m"])
        self.assertFalse(list((self.home / "downloads").glob("*")))

    @unittest.skipUnless(importlib.util.find_spec("rlottie_python") and importlib.util.find_spec("PIL"),
                         "install frames extra")
    def test_media_frames(self):
        from .test_frames import sticker
        from io import BytesIO
        import base64
        from PIL import Image
        self.configure()
        sticker(self.home)
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        opts = dict(account="work", ref=f"m1:202:{CHAT}:82:7", frames=3, allow_original=True)
        for change in (dict(album=True), dict(allow_original=False), dict(frames=True), dict(frames=7)):
            self.assertEqual(self.tool("media_preview", **dict(opts, **change))["error"]["code"], "INVALID_ARGUMENT")
        for change, reason in ((dict(max_bytes=1), "SIZE_LIMIT"), (dict(ref="m1:202:13:82"), "ACCESS_DENIED")):
            self.assertEqual(self.tool("media_preview", **dict(opts, **change))["error"]["code"], reason)
        self.assertFalse((self.home / "streams").exists())
        reply = self.rpc("tools/call", name="tg_media_preview", arguments=opts)["result"]
        data = reply["structuredContent"]["data"]
        self.assertEqual([i["time_ms"] for i in data["items"]], [0, 67, 133])
        self.assertNotIn("path", data)
        self.assertNotIn("_image", data)
        text, block = reply["content"]
        self.assertEqual(block["mimeType"], "image/jpeg")
        with Image.open(BytesIO(base64.b64decode(block["data"], validate=True))) as im:
            self.assertEqual(im.size, (672, 224))
        self.assertFalse(list((self.home / "downloads").iterdir()))

    @unittest.skipUnless(importlib.util.find_spec("rlottie_python") and importlib.util.find_spec("PIL"),
                         "install frames extra")
    def test_frames_cancel_releases_renderer(self):
        from .test_frames import sticker
        self.configure()
        sticker(self.home)
        pause = self.home / "pause-clip"
        pause.touch()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        opts = dict(account="work", chat_id=CHAT, message_id=82, frames=3, allow_original=True)
        self.send_request("tools/call", name="tg_media_preview", arguments=opts)
        self.assert_handler("transfer started")
        notice = {"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": self.seq}}
        self.proc.stdin.write(json.dumps(notice) + "\n")
        self.proc.stdin.flush()
        self.assert_handler("transfer stopped")
        pause.unlink()
        self.assertTrue(self.tool("media_preview", **opts)["ok"])
        self.assertFalse(list((self.home / "downloads").iterdir()))

    def test_media_cache_respects_grants_and_size_on_hit(self):
        from .test_media_cache import enable
        enable(self)
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1")
        ref = dict(account="work", chat_id=CHAT, message_id=42)
        self.assertEqual(self.tool("download", **ref)["data"]["cache"], "miss")
        hit = self.tool("download", **ref)
        self.assertEqual(hit["data"]["cache"], "hit")
        self.assertEqual(hit["data"]["transferred_bytes"], 0)
        self.assertNotIn("path", hit["data"])
        self.assertFalse(self.tool("download", **dict(ref, account="home"))["ok"])
        self.assertFalse(self.tool("download", **dict(ref, chat_id="73"))["ok"])
        self.assertEqual(self.tool("download", **ref, max_bytes=3)["error"]["code"], "SIZE_LIMIT")
        (self.home / "restricted").touch()
        self.assertEqual(self.tool("download", **ref)["error"]["code"], "PROTECTED_MEDIA")
        self.assertEqual((self.home / "streams").read_text().splitlines(), ["42 0"])

    def test_reaction_preview(self):
        from .test_send_media import sample
        import base64
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "90")
        (self.home / "emoji.webp").write_bytes(sample("webp"))
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--download-mib", "1", "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, message_id=62)
        obj = self.tool("reactions", **args)["data"]
        self.assertEqual(obj["mine"], ["👌"])
        eid = obj["custom_emoji"][0]["id"]
        denied = self.tool("emoji", account="work", ref="m1:202:12:62", emoji_id=eid)
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "emoji-lookups").exists())
        result = self.rpc("tools/call", name="tg_emoji", arguments=dict(args, emoji_id=eid))["result"]
        self.assertNotIn("_image", result["structuredContent"]["data"])
        image = result["content"][1]
        self.assertEqual((image["type"], image["mimeType"]), ("image", "image/webp"))
        self.assertEqual(base64.b64decode(image["data"]), sample("webp"))
        self.assertFalse(list((self.home / "downloads").iterdir()))
        args.update(mode="set", reaction="custom:" + eid)
        key = self.tool("react", **args)["data"]["plan_id"]
        self.approve(key)
        receipt = self.tool("react", **args, execute=key)
        self.assertTrue(receipt["ok"], receipt)
        self.assertEqual(receipt["data"]["mine"], [args["reaction"]])
        self.assertEqual(receipt["data"]["status"], "verified")

    def test_mutation(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, message_id=71)
        denied = self.tool("delete_message", **dict(args, chat_id="-77"), scope="self")
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        edit = self.tool("edit_message", **args, text="updated")
        self.assertTrue(edit["ok"], edit)
        self.assertEqual(edit["data"]["effect"]["before"], "سلام 👋")
        key = self.tool("delete_message", **args, scope="everyone")["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(key)
        out = self.tool("delete_message", **args, scope="everyone", execute=key)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["data"]["verification"], "delete_ack_and_empty")

    def test_topic_admin_opt_in(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        self.assertNotIn("tg_manage_topic", str(self.rpc("tools/list")))
        args = dict(chat_id=CHAT, action="close", topic=17)
        self.assertIn("error", self.rpc("tools/call", name="tg_manage_topic", arguments=dict(account="work", **args)))
        batch = self.tool("batch", account="work", requests=[dict(op="manage_topic", id="a", args=args)])
        self.assertFalse(batch["data"][0]["ok"])
        self.assertFalse((self.home / "writes").exists())

    def test_folder_scope_and_receipt(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", "work:*", "--allow", "home:73", "--manage-folders", "--writes", "reviewed")
        args = dict(action="add", peer_id="73", folder_id=2)
        req = [dict(id="f", op="folders", args=dict(query="work"))]
        self.assertEqual(self.tool("folders", account="home")["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("manage_folder", account="home", **args)["error"]["code"], "ACCESS_DENIED")
        denied = self.tool("batch", account="home", requests=req)["data"][0]
        self.assertEqual(denied["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.tool("batch", account="work", requests=req)["data"][0]["data"][0]["folder_id"], 2)
        plan = self.tool("manage_folder", account="work", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(plan)
        result = self.tool("manage_folder", account="work", **args, execute=plan)
        self.assertTrue(result["ok"], result)
        receipt = self.tool("receipt", account="work", plan_id=plan)
        self.assertEqual(receipt["data"]["folder_id"], 2)
        self.assertEqual(self.tool("receipt", account="work", chat_id="73", plan_id=plan)["error"]["code"], "ACCESS_DENIED")
        row, = self.tool("folders", account="work", view="detail", folder_id=2)["data"]
        self.assertIn("73", row["include"])
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["update:2"])

    def test_topic_admin(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "120")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--manage-topics", "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, action="rename", topic=17, title="خبر")
        self.assertEqual(self.tool("manage_topic", **dict(args, chat_id="-77"))["error"]["code"], "ACCESS_DENIED")
        key = self.tool("manage_topic", **args)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(key)
        result = self.tool("manage_topic", **args, execute=key)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["topic"], 17)
        self.assertEqual(self.tool("receipt", account="work", chat_id=CHAT, plan_id=key)["data"]["status"], "verified")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["rename"])

    def test_saved_empty_boundary_on_wire(self):
        self.configure()
        (self.home / "short-history").touch()
        (self.home / "empty-boundary").touch()
        self.start_server()
        self.open_mcp("--allow", "work:self")
        first = self.tool("saved", account="work", limit=2)
        self.assertTrue(first["meta"]["partial"])
        self.assertTrue(first["meta"]["next_cursor"])
        second = self.tool("saved", account="work", limit=2, cursor=first["meta"]["next_cursor"])
        self.assertEqual([row["id"] for row in first["data"] + second["data"]], ["24", "23", "21", "20"])

    def test_scheduled_history_bounds_across_transports(self):
        self.configure()
        (self.home / "short-history").touch()
        args = ("--agent", "--account", "work", "--view", "brief", "history", "202", "--scheduled", "--max-id", "4")
        direct = self.invoke(*args)
        self.start_server()
        ipc = self.invoke(*args)
        self.open_mcp("--allow", "work:202")
        base = dict(account="work", chat_id="202", scheduled=True, max_id=4)
        mcp = self.tool("history", **base)
        for result in (direct, ipc, mcp):
            self.assertTrue(result["ok"], result)
            self.assertEqual([row["id"] for row in result["data"]], ["3", "2", "1"])
        self.assertEqual(direct["meta"]["transport"], "direct")
        self.assertEqual(ipc["meta"]["transport"], "ipc")
        self.assertEqual([row["id"] for row in self.tool("history", **base, min_id=2)["data"]], ["3"])
        invalid = self.tool("history", account="work", chat_id="202", max_id=2**31)
        self.assertEqual(invalid["error"]["code"], "INVALID_ARGUMENT")


    def test_partial_history_and_saved_across_transports(self):
        self.configure()
        (self.home / "short-history").touch()
        (self.home / "history-gap").touch()
        args = ("--account", "work", "--view", "brief", "history", "me")
        direct = self.invoke("--direct", *args)
        self.start_server()
        ipc = self.invoke(*args)
        self.open_mcp("--allow", "work:self")
        saved = self.tool("saved", account="work")
        for result in (direct, ipc, saved):
            self.assertTrue(result["ok"], result)
            self.assertEqual([row["id"] for row in result["data"]], ["24", "22"])
            self.assertTrue(result["meta"]["partial"])
            self.assertIsNone(result["meta"]["has_more"], result["meta"])
        self.assertEqual(direct["meta"]["transport"], "direct")
        self.assertEqual(ipc["meta"]["transport"], "ipc")

    def test_saved_grants(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", "home:-77", "--allow", "work:self", "--allow", "work:-77", "--writes", "reviewed")
        args = dict(account="work", chat_id="-77", message_id=81)
        self.assertEqual(self.tool("saved", account="home")["error"]["code"], "ACCESS_DENIED")
        for bad in (dict(args, account="home"), dict(args, chat_id="73")):
            self.assertEqual(self.tool("save_message", **bad)["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "source-read").exists())
        req = [dict(id="q", op="saved", args=dict(query="طرح"))]
        self.assertEqual(self.tool("batch", account="home", requests=req)["data"][0]["error"]["code"], "ACCESS_DENIED")
        item = self.tool("batch", account="work", requests=req)["data"][0]["data"][0]
        self.assertEqual(item["ref"], "m1:202:202:90")
        self.assertEqual(self.tool("saved", account="work", ref=item["ref"])["data"], [item])
        key = self.tool("save_message", **args)["data"]["plan_id"]
        self.approve(key)
        saved = self.tool("save_message", **args, execute=key)["data"]
        self.assertEqual(saved["ref"], "m1:202:202:91")
        receipt = self.tool("receipt", account="work", chat_id="-77", plan_id=key)
        self.assertEqual(receipt["data"]["status"], "verified")

    def test_no_saved_by_default(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        tools = str(self.rpc("tools/list"))
        self.assertNotIn("tg_saved", tools)
        self.assertNotIn("tg_save_message", tools)
        batch = self.tool("batch", account="work", requests=[dict(id="q", op="saved", args={})])
        self.assertEqual(batch["data"][0]["error"]["code"], "ACCESS_DENIED")

    def test_transfer_grants(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--allow", "work:-77", "--writes", "reviewed")
        args = dict(account="work", chat_id=CHAT, from_chat_id="-77", message_id=81, topic=7)
        for name in ("copy_message", "forward_message"):
            for key in ("chat_id", "from_chat_id"):
                out = self.tool(name, **{**args, key: "73"})
                self.assertEqual(out["error"]["code"], "ACCESS_DENIED")
        self.assertFalse((self.home / "source-read").exists())
        key = self.tool("copy_message", **args)["data"]["plan_id"]
        self.approve(key)
        result = self.tool("copy_message", **args, execute=key)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["attribution"], "remove")

    def test_polls(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "10")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        target = dict(account="work", chat_id=CHAT, message_id=85)
        bad = dict(target, chat_id="73")
        for op in ("poll_results", "close_poll"):
            self.assertEqual(self.tool(op, **bad)["error"]["code"], "ACCESS_DENIED")
        row = self.tool("poll_results", **target)["data"]
        self.assertEqual(row["counts"], "complete")
        self.assertNotIn("70707070", str(row))
        send = dict(account="work", chat_id=CHAT, question="When?", options=["A", "B"], public_voters=True)
        self.assertEqual(self.tool("send_poll", **dict(send, options=["A"]))["error"]["code"], "INVALID_ARGUMENT")
        key = self.tool("send_poll", **send)["data"]["plan_id"]
        self.assertFalse((self.home / "writes").exists())
        self.approve(key)
        self.assertEqual(self.tool("send_poll", **send, execute=key)["data"]["status"], "verified")
        key = self.tool("close_poll", **target)["data"]["plan_id"]
        self.approve(key)
        result = self.tool("close_poll", **target, execute=key)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"]["status"], "verified")
        self.assertTrue(self.tool("poll_results", **target)["data"]["closed"])

    def test_scheduled_queue(self):
        from .test_scheduled import future
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "120")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        target = dict(account="work", chat_id=CHAT, topic=7)
        send = dict(target, text="سلام 🌱", at=future())
        self.assertEqual(self.tool("schedule", **dict(send, chat_id="73"))["error"]["code"], "ACCESS_DENIED")
        for op, args in (("schedule", send), ("reschedule", dict(target, scheduled_id=101, at=future(2))),
                         ("cancel_scheduled", dict(target, scheduled_id=101))):
            plan = self.tool(op, **args)
            self.assertTrue(plan["ok"], plan)
            key = plan["data"]["plan_id"]
            self.approve(key)
            result = self.tool(op, **args, execute=key)
            self.assertTrue(result["ok"], result)
            self.assertEqual(result["data"]["delivery"], "unconfirmed")
            page = self.tool("history", account="work", chat_id=CHAT, scheduled=True)
            self.assertEqual(page["meta"]["id_kind"], "scheduled_id")
            self.assertEqual([x["id"] for x in page["data"]], [] if op == "cancel_scheduled" else ["101"])
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["schedule", "reschedule", "cancel"])

    def test_private_drafts(self):
        self.configure()
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--drafts", "--writes", "reviewed")
        target = dict(account="work", chat_id=CHAT, topic=7)
        for op in ("draft", "clear_draft", "save_draft"):
            args = dict(target, chat_id="73")
            if op == "save_draft":
                args["text"] = "new"
            self.assertEqual(self.tool(op, **args)["error"]["code"], "ACCESS_DENIED")
        snap = self.tool("draft", **target)["data"]
        batch = self.tool("batch", account="work", requests=[dict(op="draft", id="a", args=dict(chat_id=CHAT, topic=7))])
        self.assertEqual(batch["data"][0]["data"], snap)
        args = dict(target, text="چند خط\n🌱", replace_version=snap["version"])
        plan = self.tool("save_draft", **args)["data"]
        self.assertEqual(plan["effect"]["before"], snap)
        self.assertFalse((self.home / "writes").exists())
        self.approve(plan["plan_id"])
        saved = self.tool("save_draft", **args, execute=plan["plan_id"])["data"]
        self.assertEqual(saved["verification"], "draft_saved")
        self.assertEqual(self.tool("draft", **target)["data"]["text"], args["text"])
        key = self.tool("clear_draft", **target)["data"]["plan_id"]
        self.approve(key)
        self.assertEqual(self.tool("clear_draft", **target, execute=key)["data"]["verification"], "draft_cleared")
        self.assertFalse(self.tool("draft", **target)["data"]["exists"])

    def test_private_drafts_opt_in(self):
        self.configure()
        self.start_server()
        self.open_mcp("--allow", ALLOW, "--writes", "reviewed")
        self.assertNotIn("tg_draft", str(self.rpc("tools/list")))
        self.assertIn("error", self.rpc("tools/call", name="tg_draft", arguments=dict(account="work", chat_id=CHAT, topic=7)))
        batch = self.tool("batch", account="work", requests=[dict(op="draft", id="a", args=dict(chat_id=CHAT, topic=7))])
        self.assertEqual(batch["data"][0]["error"]["code"], "ACCESS_DENIED")
        self.assertNotIn("سلام", str(batch))
