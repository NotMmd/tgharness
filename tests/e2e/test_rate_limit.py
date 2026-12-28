from .base import OfflineCase
from tgharness.core import limits


class RateLimitTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.session = self.home / "sessions" / "home.session"

    def test_temporary_profile_across_cli_and_running_daemon(self):
        args = ("--agent", "--account", "home")
        self.start_server()
        self.invoke(*args, "limits-set", "--read", "22")
        limits.reserve(self.session, "read", cost=15)
        active = self.invoke(*args, "limits-set", "--profile", "conservative", "--ttl", "30m")["data"]
        self.assertEqual((active["configured"]["read"], active["effective"]["read"]), (22, 15))
        self.assertEqual(active["temporary"]["remaining_seconds"], 1800)
        self.assertIsNone(self.invoke("--account", "work", "limits")["data"]["temporary"])
        err = self.invoke(*args, "history", "123", code=1)["error"]
        self.assertEqual((err["code"], err["bucket"], err["limit"]), ("LOCAL_RATE_LIMIT", "read", 15))
        updated = self.invoke(*args, "limits-set", "--read", "24")["data"]
        self.assertEqual(updated["temporary"]["expires_at"], active["temporary"]["expires_at"])
        cleared = self.invoke(*args, "limits-set", "--clear-profile")["data"]
        self.assertIsNone(cleared["temporary"])
        self.assertEqual((cleared["effective"]["read"], cleared["remaining"]["read"]), (24, 9))
        self.assertEqual(self.invoke(*args, "history", "123")["meta"]["transport"], "ipc")
        self.assertFalse((self.home / "writes").exists())

    def test_temporary_profile_expires_between_processes_without_a_timer(self):
        from unittest.mock import patch
        # Simulate shutdown with an active cap, then start a fresh CLI after its deadline.
        with patch.object(limits, "now", return_value=1000):
            limits.configure(self.session, {"profile": "conservative", "ttl": "30m"})
            active = limits.configure(self.session, {"read": 23})
            self.assertEqual(active["effective"]["read"], 15)
        restored = self.invoke("--agent", "--account", "home", "limits")["data"]
        self.assertIsNone(restored["temporary"])
        self.assertEqual(restored["effective"]["read"], 23)

    def test_temporary_profile_invalid_cli_never_tunes(self):
        args = ("--agent", "--account", "home")
        pair = ("--profile", "conservative", "--ttl", "1h")
        self.invoke("--agent", "limits-set", *pair, code=1)
        for flags in (pair[:2], pair[2:], ("--profile", "conservative", "--ttl", "0m"),
                      (*pair, "--write", "1"), (*pair, "--reset"), ("--clear-profile", "--read", "1")):
            with self.subTest(flags=flags):
                err = self.invoke(*args, "limits-set", *flags, code=1)["error"]
                self.assertEqual(err["code"], "INVALID_ARGUMENT")
        doc = self.invoke(*args, "limits")["data"]
        self.assertIsNone(doc["temporary"])
        self.assertEqual(doc["configured"], limits.DEFAULTS)

    def test_direct_before_connect_and_one_shot(self):
        limits.configure(self.session, {"burst": 12})
        for _ in range(12):
            limits.reserve(self.session, "read", direct=True)
        err = self.invoke("--agent", "--direct", "me", code=1)["error"]
        self.assertEqual((err["code"], err["bucket"]), ("LOCAL_RATE_LIMIT", "direct"))
        self.assertTrue(0 < err["retry_after"] <= 60)
        self.invoke("--agent", "--no-rate-limit", "me")
        self.invoke("me", code=1)
        self.invoke("--account", "work", "me")
        self.invoke("--json", "--no-rate", "me", code=2)

    def test_same_policy_for_both_and_live_cli_tuning(self):
        (self.home / "premium").touch()
        args = ("--agent", "--json", "--account", "home")
        doc = self.invoke(*args, "limits")["data"]
        self.assertEqual(doc["effective"]["read"], 30)
        self.invoke("--agent", "limits-set", "--read", "2", code=1)
        self.invoke(*args, "limits-set", "--read", "0", code=1)
        updated = self.invoke(*args, "limits-set", "--read", "2", "--wait-ms", "0", "--connections", "5")
        self.assertEqual(updated["data"]["configured"]["connections"], 5)
        self.invoke(*args, "history", "123")
        self.start_server()
        self.invoke(*args, "history", "123")
        err = self.invoke(*args, "history", "123", code=1)["error"]
        self.assertEqual((err["bucket"], err["limit"]), ("read", 2))
        self.assertEqual(self.invoke(*args, "limits")["data"]["remaining"]["read"], 0)
        self.invoke("--no-rate-limit", *args, "history", "123")
        self.invoke(*args, "history", "123", code=1)
        self.assertEqual(self.invoke(*args, "limits-set", "--reset")["data"]["remaining"]["read"], 28)
        self.assertEqual(self.invoke("--account", "work", "limits")["data"]["remaining"]["read"], 30)
        self.assertFalse((self.home / "writes").exists())

    def test_premium_wait_is_not_an_ordinary_failure(self):
        (self.home / "premium-flood").touch()
        err = self.invoke("history", "123", code=1)["error"]
        self.assertEqual((err["code"], err["retry_after"]), ("FLOOD_PREMIUM_WAIT", 45))
        self.assertEqual(err["suggested_action"], {"op": "wait", "retry_after": 45})
        self.invoke("--account", "home", "limits-set", "--reset")
        self.assertEqual(self.invoke("--no-rate-limit", "me", code=1)["error"]["code"], "FLOOD_WAIT")

    def test_chat_limit_preserves_approval_and_waits_survive_tuning(self):
        self.start_server()
        cmd = ("--agent", "--account", "home", "send", "@example", "per-chat")
        limits.configure(self.session, {"per_chat": 1, "burst": 8})
        limits.charge_chat(self.session, "-1001234567890")
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        err = self.invoke(*cmd, "--execute", key, code=1)["error"]
        self.assertEqual(err["bucket"], "per_chat")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "approved")
        self.invoke("--agent", "--account", "home", "limits-set", "--per-chat", "2")
        self.assertEqual(self.invoke(*cmd, "--execute", key)["data"]["status"], "verified")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_flood_wait_blocks_override_across_processes(self):
        (self.home / "rate-flood").touch()
        err = self.invoke("history", "123", code=1)["error"]
        self.assertEqual(err["code"], "FLOOD_WAIT")
        (self.home / "rate-flood").unlink()
        self.assertEqual(self.invoke("--no-rate-limit", "me", code=1)["error"]["code"], "FLOOD_WAIT")
        self.invoke("--account", "work", "me")

    def test_flood_during_submission_is_not_a_retryable_write(self):
        self.start_server()
        cmd = ("--agent", "--account", "home", "send", "@example", "write-flood")
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        result = self.invoke(*cmd, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "OUTCOME_UNKNOWN")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(result["error"]["suggested_action"], {"op": "receipt", "input": {"plan_id": key}})
        self.assertEqual(self.invoke("--no-rate-limit", "me", code=1)["error"]["code"], "FLOOD_WAIT")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "outcome_unknown")

    def test_throttled_write_does_not_consume_or_grant_review(self):
        self.start_server()
        cmd = ("--agent", "--account", "home", "send", "@example", "hello")
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        limits.configure(self.session, {"burst": 12})
        for _ in range(10):
            limits.reserve(self.session, "write")
        execute = (*cmd, "--execute", key)
        self.assertEqual(self.invoke(*execute, code=1)["error"]["code"], "LOCAL_RATE_LIMIT")
        self.assertEqual(self.invoke("--no-rate-limit", *execute, code=1)["error"]["code"], "APPROVAL_REQUIRED")
        self.approve(key)
        self.invoke(*execute, code=1)
        self.assertFalse((self.home / "writes").exists())
        self.invoke("--no-rate-limit", *execute)
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)
