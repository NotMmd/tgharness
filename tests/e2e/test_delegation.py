"""Opt-in automation through the installed CLI, no terminal or Telegram network."""
from .base import OfflineCase


class Delegation(OfflineCase):
    send = ("--agent", "--account", "work", "send", "@example", "hello")

    def enable(self, flags="agent_writes: true", uid=202):
        self.configure()
        self.config.write_text(self.config.read_text().replace(
            "session_name: office", f"session_name: office, expected_id: {uid}, {flags}"))

    admin = ("account", "permissions", "work")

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
