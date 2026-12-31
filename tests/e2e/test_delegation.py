"""Opt-in automation through the installed CLI, no terminal or Telegram network."""
from .base import OfflineCase


class Delegation(OfflineCase):
    send = ("--agent", "--account", "work", "send", "@example", "hello")

    def enable(self, flags="agent_writes: true", uid=202):
        self.configure()
        self.config.write_text(self.config.read_text().replace(
            "session_name: office", f"session_name: office, expected_id: {uid}, {flags}"))

    admin = ("account", "permissions", "work")

    def test_local_cli_compatibility(self):
        import json
        self.configure()
        args = ("--account", "work")
        self.invoke(*args, "python", "return 3", code=1)
        self.invoke("--agent", *self.admin, "--local-cli", code=1)
        grant = self.invoke(*self.admin, "--local-cli", "--expected-id", "202")["data"]
        self.assertTrue(grant["local_cli"])
        self.assertFalse(grant["agent_login"] or grant["agent_writes"])
        self.assertEqual(self.invoke(*args, "python", "return 3")["data"], 3)
        self.invoke("--agent", *args, "python", "return 3", code=1)
        self.invoke("--account", "home", "python", "return 3", code=1)
        self.start_server()
        batch = [{"command": "me"}] * 9 + [{"command": "send", "args": {"chat_id": 73, "text": "local"}}]
        denied = self.invoke("--agent", *args, "batch", "--operations", json.dumps(batch), code=1)
        self.assertEqual(denied["error"]["code"], "READ_ONLY")
        self.assertFalse((self.home / "writes").exists())
        out = self.invoke(*args, "batch", "--operations", json.dumps(batch))["data"]
        self.assertEqual(out["executed"], 10)
        self.assertTrue(out["completed"], out)
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office 73"])
        self.assertFalse(self.invoke(*self.admin, "--off")["data"]["local_cli"])
        self.invoke(*args, "python", "return 3", code=1)

    def test_local_read_budget_and_resume(self):
        import sys
        from pathlib import Path
        if not (Path(sys.prefix) / "share/tgharness/o200k_base.json").exists():
            self.skipTest("requires offline tokenizer data")
        self.enable("local_cli: true")
        for op in [("history", "@example"), ("search", "@example", "abc")]:
            args = ("--account", "work", "--view", "brief", *op)
            first = self.invoke(*args, "--max-tokens", "410")
            self.assertLessEqual(first["meta"]["tokens"], 410)
            self.assertFalse(any(k.startswith("_page") for k in first["meta"]))
            self.assertTrue(first["meta"]["next_cursor"])
            self.invoke(*args, "--cursor", first["meta"]["next_cursor"])
            self.assertEqual(self.invoke(*args, "--max-tokens", "1", code=1)["error"]["code"], "ITEM_TOO_LARGE")
            if op[0] == "history":
                self.start_server()

    def test_local_failed_batch_exit(self):
        import json
        self.enable("local_cli: true")
        ops = [dict(command="history", args=dict(chat_id=73, limit=-1)), dict(command="me")]
        args = ("--account", "work", "batch", "--operations", json.dumps(ops))
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            for flags, count in [((), 1), (("--continue-on-error",), 2)]:
                out = self.invoke(*args, *flags, code=1)
                self.assertFalse(out["ok"])
                self.assertEqual(out["meta"]["transport"], transport)
                self.assertEqual(out["error"]["code"], "BATCH_FAILED")
                self.assertFalse(out["error"]["retryable"])
                self.assertFalse(out["data"]["completed"])
                self.assertEqual(out["data"]["executed"], count)
                self.assertEqual(out["data"]["results"][0]["response"]["error"]["code"], "INVALID_ARGUMENT")

    def test_local_mixed_batch_oversize(self):
        import json
        self.enable("local_cli: true")
        self.config.write_text(self.config.read_text() + "  ipc_frame_bytes: 1024\n")
        self.start_server()
        read = dict(command="search", args=dict(chat_id="@example", query="abc", view="brief"))
        send = dict(command="send", args=dict(chat_id=73, text="local"))
        args = ("--account", "work", "batch", "--operations")
        for ops, expected in [([send, read], [True, True]),
                              ([read, send, dict(command="history", args=dict(chat_id=73, limit=-1))],
                               [True, True, False])]:
            out = self.invoke(*args, json.dumps(ops), code=1)
            self.assertEqual(out["error"]["code"], "BATCH_RESULT_TRUNCATED")
            self.assertIn("Do not replay", out["error"]["next_action"])
            self.assertFalse(out["error"]["retryable"])
            self.assertEqual(out["data"]["executed"], len(expected))
            self.assertEqual(out["data"]["completed"], all(expected))
            self.assertEqual(out["data"]["item_ok"], expected)
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office 73"] * 2)
        self.assertEqual(self.invoke(*args, json.dumps([read]), code=1)["error"]["code"], "FRAME_TOO_LARGE")

    def test_local_cli_path_and_flood(self):
        self.enable("local_cli: true")
        args = ("--account", "work")
        (self.home / "outside.apk").write_bytes(b"native")
        self.start_server()
        out = self.invoke(*args, "upload", "73", "outside.apk", "--reply-to", "42", "--silent")
        self.assertTrue(out["meta"]["local_limit_skipped"])
        self.invoke(*args, "send", "73", "write-flood", code=1)
        self.invoke(*args, "send", "73", "never", code=1)
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office 73", "office 73"])

    def test_local_cli_all_media_signatures(self):
        import asyncio
        import inspect
        from pyrogram import Client
        from tgharness.core.gateway import dispatch_convenience

        class Stub:
            def __getattr__(self, name):
                async def send(**kwargs):
                    inspect.signature(getattr(Client, name)).bind(self, **kwargs)
                    self_name = name.removeprefix("send_")
                    return kwargs[self_name]
                return send

        for kind in ("voice", "photo", "document", "video", "video_note", "sticker", "audio", "animation"):
            with self.subTest(kind=kind):
                args = dict(media_type=kind, file="/media/local", chat_id=73, reply_to_message_id=42)
                self.assertEqual(asyncio.run(dispatch_convenience(Stub(), "send_media", args))[0], args["file"])

    def test_unattended_big_document(self):
        self.enable()
        (self.home / "outbox").mkdir()
        with (self.home / "outbox" / "build.apk").open("wb") as stream:
            stream.truncate(109 * 1024**2)
        self.start_server()
        out = self.invoke("--agent", "--account", "work", "upload", "@example", "build.apk")
        self.assertEqual(out["data"]["status"], "verified")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])

    def test_full_access_direct(self):
        self.configure()
        before = self.config.read_bytes()
        self.assertFalse(self.invoke(*self.admin)["data"]["agent_writes"])
        self.invoke("--agent", *self.admin, "--full", code=1)
        self.invoke(*self.admin, "--full", "--expected-id", "999", code=1)
        self.invoke(*self.admin, "--full", "--create", "--expected-id", "202", code=1)
        self.assertEqual(before, self.config.read_bytes())
        data = self.invoke(*self.admin, "--full")["data"]
        self.assertEqual(data["expected_id"], 202)
        self.assertTrue(data["agent_writes"] and data["agent_login"])
        self.assertEqual(self.config.stat().st_mode & 0o777, 0o600)
        self.assertFalse(self.invoke("account", "permissions", "home")["data"]["agent_login"])
        self.assertEqual(self.invoke(*self.send)["data"]["status"], "verified")
        self.assertFalse(self.invoke(*self.admin, "--off")["data"]["agent_login"])
        self.invoke(*self.send, code=1)
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_full_access_login_needs_pin_and_helper(self):
        self.configure()
        (self.home / "delegated-login").touch()
        before = self.config.read_bytes()
        self.start_server(work_error="AUTH_REQUIRED")
        cmd = (*self.admin, "--full", "--expected-id", "202")
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "LOGIN_HELPER_REQUIRED")
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\nprintf "PRIVATE_%s" "$2"\n')
        helper.chmod(0o700)
        self.invoke(*self.admin, "--full", code=1)
        self.assertEqual(before, self.config.read_bytes())
        self.assertFalse((self.home / "signed-in").exists())

    def test_full_access_first_login(self):
        self.configure()
        (self.home / "delegated-login").touch()
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\nprintf "PRIVATE_%s" "$2"\n')
        helper.chmod(0o700)
        self.start_server(work_error="AUTH_REQUIRED")
        result = self.invoke(*self.admin, "--full", "--expected-id", "202")
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertTrue((self.home / "signed-in").exists())
        self.assertEqual(self.invoke(*self.send)["data"]["sender_id"], "202")

    def test_full_access_stale_config_does_not_overwrite(self):
        self.configure()
        self.start_server()
        self.config.write_text(self.config.read_text().replace("office", "other"))
        before = self.config.read_bytes()
        self.invoke(*self.admin, "--full", code=1)
        self.assertEqual(self.config.read_bytes(), before)

    def test_full_access_stale_grant_type_is_not_restored(self):
        self.enable()
        self.start_server()
        self.config.write_text(self.config.read_text().replace("agent_writes: true", "agent_writes: 1"))
        before = self.config.read_bytes()
        res = self.invoke("account", "permissions", "home", "--full", code=1)
        self.assertEqual(res["error"]["code"], "CONFIG_CHANGED")
        self.assertEqual(self.config.read_bytes(), before)

    def test_full_access_owner_change_during_login(self):
        self.configure()
        (self.home / "delegated-login").touch()
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\nprintf "owner_change: true\\n" >> test.yaml\nprintf "PRIVATE_%s" "$2"\n')
        helper.chmod(0o700)
        result = self.invoke(*self.admin, "--full", "--expected-id", "202", code=1)
        self.assertEqual(result["error"]["code"], "CONFIG_CHANGED")
        self.assertNotIn("agent_writes", self.config.read_text())
        self.assertFalse((self.home / "signed-in").exists())

    def test_full_access_rejects_ambiguous_or_conflicting_selection(self):
        self.enable("agent_login: false")
        before = self.config.read_bytes()
        self.invoke("--account", "home", *self.admin, "--full", code=1)
        self.invoke("--no-rate-limit", *self.admin, "--full", code=1)
        self.invoke(*self.admin, "--full", "--expected-id", "101", code=1)
        self.invoke(*self.admin, "--full", "--kind", "bot", code=1)
        self.invoke("account", "permissions", "office", "--full", "--create", "--expected-id", "202", code=1)
        self.assertEqual(before, self.config.read_bytes())

    def test_full_access_create_ipc(self):
        self.configure()
        self.start_server()
        cmd = ("account", "permissions", "extra", "--full")
        self.invoke(*cmd, "--create", code=1)
        res = self.invoke(*cmd, "--create", "--kind", "user", "--expected-id", "101")
        self.assertEqual(res["data"]["account"], "extra")
        self.assertTrue(self.invoke(*cmd)["data"]["agent_writes"])
        self.assertEqual(self.invoke("--agent", "--account", "extra", "me")["data"]["id"], 101)

    def test_delegated_send(self):
        self.enable()
        self.assertEqual(self.invoke("--direct", *self.send)["data"]["status"], "verified")
        self.start_server()
        res = self.invoke(*self.send)
        self.assertEqual(res["meta"]["transport"], "ipc")
        self.assertEqual(res["data"]["sender_id"], "202")
        self.assertEqual(self.invoke("receipt", res["data"]["plan_id"])["data"]["status"], "verified")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 2)

    def test_delegated_preview_never_grants(self):
        self.enable()
        self.start_server()
        key = self.invoke(*self.send, "--dry-run")["data"]["plan_id"]
        result = self.invoke(*self.send, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "APPROVAL_REQUIRED")
        self.invoke("--agent", "--account", "home", "send", "@example", "no", code=1)
        self.invoke("--agent", "--account", "work", "raw", "test", code=1)
        self.assertFalse((self.home / "writes").exists())

    def test_delegated_replay(self):
        self.enable()
        self.start_server()
        cmd = ("--request-id", "one-intent", *self.send[:-1], "lost")
        out = self.invoke(*cmd, code=1)
        self.assertEqual(out["error"]["code"], "OUTCOME_UNKNOWN")
        self.assertEqual(out["error"]["suggested_action"]["op"], "receipt")
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_delegated_rejects_unpinned_or_wrong_account(self):
        self.enable(uid=999)
        self.invoke(*self.send, code=1)
        self.enable(uid="null")
        self.invoke(*self.send, code=1)
        self.enable(flags='agent_writes: "true"')
        self.invoke(*self.send, code=1)
        self.assertFalse((self.home / "writes").exists())

    def test_delegated_reaction_and_schema(self):
        self.enable()
        alias = ("--agent", "--account", "work")
        schema = self.invoke(*alias, "schema", "react")["data"]
        self.assertEqual(schema["write_mode"], "auto")
        self.assertEqual(schema["input_schema"]["properties"]["account"]["const"], "work")
        data = self.invoke(*alias, "react", "@example", "62", "set", "🔥")["data"]
        self.assertEqual(data["mine"], ["🔥"])

    def test_delegated_login_ipc_and_sender_pin(self):
        self.enable("agent_login: true")
        (self.home / "delegated-login").touch()
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\nprintf "PRIVATE_%s" "$2"\n')
        helper.chmod(0o700)
        self.start_server(work_error="AUTH_REQUIRED")
        cmd = ("--agent", "account", "login", "work")
        self.assertEqual(self.invoke(*cmd)["meta"]["transport"], "ipc")
        self.assertEqual(self.invoke("--agent", "--account", "work", "me")["data"]["id"], 202)
        (self.home / "switched").touch()
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "SENDER_MISMATCH")

    def test_local_cli_mtproto_bot_upload(self):
        self.enable("local_cli: true, kind: bot")
        (self.home / "office-bot").touch()
        (self.home / "outside.apk").write_bytes(b"native")
        self.invoke("--account", "work", "upload", "73", "outside.apk", "--reply-to", "42", "--silent")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office 73"])

    def test_delegated_mtproto_bot(self):
        self.enable("agent_login: true, agent_writes: true, kind: bot")
        (self.home / "delegated-login").touch()
        (self.home / "office-bot").touch()
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\n[ "$2" = bot_token ] && printf 202:synthetic\n')
        helper.chmod(0o700)
        result = self.invoke("--agent", "account", "login", "work")
        self.assertEqual(result["data"]["kind"], "bot")
        self.assertNotIn("synthetic", str(result))
        self.assertEqual(self.invoke(*self.send)["data"]["sender_id"], "202")

    def test_delegated_login(self):
        self.enable("agent_login: true")
        (self.home / "delegated-login").touch()
        helper = self.home / "login-helper"
        helper.write_text('#!/bin/sh\n[ "$1" = work ] || exit 1\nprintf "PRIVATE_%s" "$2"\n')
        helper.chmod(0o700)
        out = self.invoke("--agent", "account", "login", "work")
        self.assertNotIn("PRIVATE", str(out))
        self.assertEqual(out["data"]["id"], "202")
        self.assertTrue((self.home / "signed-in").exists())
        self.invoke(*self.send, code=1)

    def test_delegated_login_denied(self):
        self.enable()
        self.invoke("--agent", "account", "login", "work", code=1)
        self.enable("agent_login: true")
        self.invoke("--agent", "account", "login", "work", "--phone", "fake", code=1)
        self.invoke("--agent", "account", "login", code=1)
        (self.home / "delegated-login").touch()
        helper = self.home / "login-helper"
        helper.write_text("#!/bin/sh\nexit 1\n")
        helper.chmod(0o755)
        out = self.invoke("--agent", "account", "login", "work", code=1)
        self.assertEqual(out["error"]["code"], "LOGIN_HELPER_REQUIRED")
        self.assertFalse((self.home / "signed-in").exists())
