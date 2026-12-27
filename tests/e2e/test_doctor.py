from .base import OfflineCase


class DoctorTests(OfflineCase):
    def test_bad_config_does_not_leak_raw_yaml(self):
        self.config.write_text("telegram: [DO_NOT_PRINT")
        result = self.invoke("--json", "doctor", code=1)
        self.assertEqual(result["error"]["code"], "INVALID_CONFIG")
        self.assertNotIn("DO_NOT_PRINT", str(result))

    def test_revoked_check_does_not_report_ready(self):
        self.configure()
        path = self.home / "sessions" / "office.session"
        path.parent.mkdir()
        path.touch()
        (self.home / "revoked").touch()
        result = self.invoke("account", "status", "work", "--check", code=1)
        self.assertEqual(result["error"]["code"], "AUTH_REQUIRED")
        self.assertEqual(result["meta"]["account"], "work")
        self.assertNotIn("internal failure", str(result))

    def test_empty_then_configured(self):
        result = self.invoke("--request-id", "local", "doctor")
        self.assertEqual(result["meta"]["transport"], "local")
        self.assertEqual(result["meta"]["request_id"], "local")
        self.assertFalse(result["data"]["configured"])
        self.assertEqual(result["data"]["next_action"], "tgharness setup")
        self.assertFalse(self.config.exists())
        self.configure()
        result = self.invoke("doctor")["data"]
        self.assertTrue(result["configured"])
        self.assertEqual([item["name"] for item in result["accounts"]], ["home", "work"])
        self.assertFalse((self.home / "sessions").exists())
        self.assertNotIn("synthetic", str(result))
        self.assertNotIn("office", str(result))

    def test_check_requires_one_valid_account_and_existing_session(self):
        self.configure()
        cmd = ("account", "status", "work")
        local = self.invoke(*cmd)["data"]
        self.assertEqual(local["auth"], "unknown")
        self.assertEqual(local["next_action"], "tgharness account login work")
        for args, code in [((*cmd, "--check"), "AUTH_REQUIRED"),
                           (("--all-accounts", *cmd, "--check"), "INVALID_ARGUMENT"),
                           (("account", "status", "missing"), "UNKNOWN_ACCOUNT"),
                           (("account", "status", "", "--check"), "INVALID_ARGUMENT")]:
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], code)
        self.assertFalse((self.home / "sessions").exists())

    def test_local_vs_explicit_check(self):
        self.configure()
        path = self.home / "sessions" / "office.session"
        path.parent.mkdir()
        path.write_bytes(b"not sqlite")
        cmd = ("account", "status", "work")
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            result = self.invoke(*cmd)
            self.assertEqual(result["meta"]["transport"], "local")
            local = result["data"]
            self.assertEqual(local["auth"], "unknown")
            self.assertTrue(local["session_exists"])
            self.assertEqual(local["socket"]["owner"], "self" if transport == "ipc" else None)
            self.assertEqual(local["next_action"], "tgharness account status work --check")
            response = self.invoke(*cmd, "--check")
            self.assertEqual(response["meta"]["account"], "work")
            self.assertEqual(response["meta"]["transport"], transport)
            self.assertEqual(response["data"]["auth"], "verified")
            self.assertEqual(response["data"]["identity"], {"id": "202", "username": "office"})
            self.assertNotIn("not sqlite", str(response))
        self.assertEqual(path.read_bytes(), b"not sqlite")

    def test_unsafe_socket_and_disabled(self):
        self.configure()
        self.socket.touch()
        cmd = ("account", "status", "work")
        self.assertEqual(self.invoke(*cmd)["data"]["socket"]["state"], "unsafe")
        self.assertEqual(self.invoke(*cmd, "--check", code=1)["error"]["code"], "UNSAFE_SOCKET")
        self.socket.unlink()
        self.config.write_text(self.config.read_text().replace("office}", "office, enabled: false}"))
        self.assertFalse(self.invoke(*cmd)["data"]["enabled"])
        self.assertEqual(self.invoke(*cmd, "--check", code=1)["error"]["code"], "ACCOUNT_DISABLED")
