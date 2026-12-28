from .base import OfflineCase


class AccountGuidance(OfflineCase):
    def session(self):
        self.configure()
        path = self.home / "sessions" / "office.session"
        path.parent.mkdir()
        path.write_bytes(b"not a database")
        return path

    def test_local_alias_is_not_a_choice_or_verified_identity(self):
        missing = self.invoke("--agent", "doctor")["data"]
        self.assertEqual(missing.get("guidance"), {"actor": "operator", "reason": "setup_required"})
        self.session()
        data = self.invoke("--agent", "doctor")["data"]
        self.assertEqual(data["default_account"], "home")
        self.assertEqual(data["guidance"], {"actor": "user", "reason": "choose_account"})
        self.assertNotIn("login", data["next_action"])
        home, work = data["accounts"]
        self.assertEqual(home["guidance"], {"actor": "user", "reason": "session_missing"})
        self.assertEqual(work["guidance"], {"actor": "agent", "reason": "verify_with_permission"})
        self.assertEqual(work["auth"], "unknown")
        self.assertNotIn("identity", work)
        self.assertNotIn("office", str(data))
        self.assertEqual(work, self.invoke("--agent", "account", "status", "work")["data"])

    def test_checked_identity_bound_to_exact_alias(self):
        self.session()
        self.start_server()
        check = ("--agent", "account", "status", "work", "--check")
        first = self.invoke(*check)["data"]
        self.assertEqual(first["guidance"], {"actor": "none", "reason": "verified"})
        self.assertEqual(first["identity"]["id"], "202")
        (self.home / "switched").touch()
        other = self.invoke(*check)["data"]
        self.assertEqual(other["identity"]["id"], "999")
        self.assertEqual(other["name"], "work")
        self.assertEqual(self.invoke(*check[:-1])["data"]["auth"], "unknown")

    def test_revoked_session_and_permission_denial_are_distinct(self):
        self.session()
        cmd = ("--agent", "account", "status", "work", "--check")
        (self.home / "revoked").touch()
        err = self.invoke(*cmd, code=1)["error"]
        self.assertEqual(err.get("guidance"), {"actor": "user", "reason": "session_revoked"})
        self.assertIn("account login work", err["next_action"])
        self.start_server()
        err = self.invoke(*cmd, code=1)["error"]
        self.assertEqual(err["guidance"]["reason"], "session_revoked")
        self.assertIn("owner", err["next_action"])
        (self.home / "revoked").unlink()
        (self.home / "identity-denied").touch()
        err = self.invoke(*cmd, code=1)["error"]
        self.assertEqual(err["code"], "ACCESS_DENIED")
        self.assertEqual(err["guidance"], {"actor": "operator", "reason": "access_denied"})
        self.assertNotIn("login", str(err))
        self.assertNotIn("PRIVATE", str(err))

    def test_expired_session_requires_user_not_alias_switch(self):
        self.session()
        (self.home / "identity-expired").touch()
        err = self.invoke("--agent", "account", "status", "work", "--check", code=1)["error"]
        self.assertEqual(err["guidance"], {"actor": "user", "reason": "session_expired"})
        self.assertIn("account login work", err["next_action"])
        self.assertNotIn("PRIVATE", str(err))

    def test_stale_daemon_with_the_same_alias_cannot_verify_another_session(self):
        path = self.session()
        self.start_server()
        self.config.write_text(self.config.read_text().replace("office", "second"))
        path.with_name("second.session").touch()
        result = self.invoke("account", "status", "work", "--check", code=1)
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["error"]["guidance"], {"actor": "operator", "reason": "session_changed"})
        self.assertIsNone(result["data"])
        for marker in ("office", "second.session", "202", "identity.id"):
            self.assertNotIn(marker, str(result["error"]))

    def test_not_a_session_is_not_missing(self):
        path = self.session()
        path.unlink()
        path.mkdir()
        cmd = ("account", "status", "work")
        local = self.invoke(*cmd)["data"]
        self.assertEqual(local["guidance"], {"actor": "operator", "reason": "session_inaccessible"})
        self.assertNotIn("login", str(local))
        self.assertEqual(self.invoke(*cmd, "--check", code=1)["error"]["code"], "SESSION_INACCESSIBLE")

    def test_malformed_and_legacy_daemons_do_not_certify_identity(self):
        import json
        import socket
        from concurrent.futures import ThreadPoolExecutor

        self.session()
        cmd = ("--agent", "account", "status", "work", "--check")
        with socket.socket(socket.AF_UNIX) as sock, ThreadPoolExecutor(1) as worker:
            sock.bind(str(self.socket))
            self.socket.chmod(0o600)
            sock.listen()
            sock.settimeout(5)

            def answer(case):
                with sock.accept()[0] as conn:
                    conn.settimeout(5)
                    req = json.loads(conn.makefile("rb").readline())
                    self.assertEqual(req["account_names"], ["work"])
                    meta = {"operation": "account_status", "request_id": req["request_id"], "account": "work"}
                    data = {"name": "work", "auth": "verified", "identity": {"id": "202", "extra": "PRIVATE"}}
                    if case == "legacy":
                        meta["operation"] = req["command"]
                    elif case == "missing":
                        del meta["account"]
                    elif case == "foreign":
                        data["name"] = "home"
                    else:
                        data["identity"]["id"] = case
                    conn.sendall(json.dumps(dict(ok=True, data=data, meta=meta, error=None)).encode() + b"\n")

            for case in ("legacy", "foreign", "missing", "0", "-1", "True", True):
                with self.subTest(case=case):
                    future = worker.submit(answer, case)
                    result = self.invoke(*cmd, code=1)
                    future.result()
                    self.assertEqual(result["meta"]["transport"], "ipc")
                    self.assertEqual(result["error"]["guidance"]["actor"], "operator")
                    self.assertEqual(result["error"]["code"], "DAEMON_OUTDATED" if case == "legacy" else "IDENTITY_UNAVAILABLE")
                    self.assertNotIn("PRIVATE", str(result))

    def test_empty_disabled_and_invalid_default_do_not_fall_back(self):
        self.configure()
        configured = self.config.read_text()
        self.config.write_text(configured.replace("office}", "office, enabled: false}"))
        err = self.invoke("--agent", "--account", "work", "me", code=1)["error"]
        self.assertEqual(err["code"], "ACCOUNT_DISABLED")
        self.assertEqual(err["guidance"]["actor"], "operator")
        for alias in ("", " work "):
            err = self.invoke("--agent", "--account", alias, "me", code=1)["error"]
            self.assertEqual(err["code"], "ACCOUNT_REQUIRED")
        self.config.write_text(configured.replace("default_account: home", "default_account: missing"))
        err = self.invoke("--agent", "doctor", code=1)["error"]
        self.assertEqual(err["code"], "INVALID_CONFIG")
        self.assertEqual(err["guidance"]["actor"], "operator")
        self.assertFalse((self.home / "sessions").exists())

    def test_partial_setup_and_missing_session_before_contact(self):
        self.configure()
        err = self.invoke("account", "status", "work", "--check", code=1)["error"]
        self.assertEqual(err["guidance"]["reason"], "session_missing")
        self.config.write_text(self.config.read_text().replace("api_hash: synthetic", "api_hash: null"))
        for cmd in (("doctor",), ("account", "status", "work")):
            status = self.invoke(*cmd)["data"]
            self.assertEqual(status["next_action"], "tgharness setup --no-login")
            self.assertEqual(status["guidance"]["actor"], "operator")
        self.assertFalse((self.home / "sessions").exists())
