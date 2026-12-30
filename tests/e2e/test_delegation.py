"""Opt-in automation through the installed CLI, no terminal or Telegram network."""
from .base import OfflineCase


class Delegation(OfflineCase):
    send = ("--agent", "--account", "work", "send", "@example", "hello")

    def enable(self, flags="agent_writes: true", uid=202):
        self.configure()
        self.config.write_text(self.config.read_text().replace(
            "session_name: office", f"session_name: office, expected_id: {uid}, {flags}"))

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
