from .base import OfflineCase
from tgharness.core import limits


class RateLimitTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.session = self.home / "sessions" / "home.session"

    def test_direct_before_connect_and_one_shot(self):
        for _ in range(12):
            limits.reserve(self.session, "read", direct=True)
        err = self.invoke("--agent", "--direct", "me", code=1)["error"]
        self.assertEqual((err["code"], err["bucket"]), ("LOCAL_RATE_LIMIT", "direct"))
        self.assertTrue(0 < err["retry_after"] <= 60)
        self.invoke("--agent", "--no-rate-limit", "me")
        self.invoke("me", code=1)
        self.invoke("--account", "work", "me")
        self.invoke("--json", "--no-rate", "me", code=2)

    def test_premium_comes_from_authenticated_user(self):
        (self.home / "premium").touch()
        self.invoke("--direct", "history", "123")
        for _ in range(59):
            limits.reserve(self.session, "read")
        self.start_server()
        err = self.invoke("history", "123", code=1)["error"]
        self.assertEqual((err["tier"], err["limit"]), ("premium", 60))
        self.invoke("--agent", "--no-rate-limit", "context", "https://t.me/example/7/42")
        self.invoke("history", "123", code=1)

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
        self.assertEqual(self.invoke("--no-rate-limit", "me", code=1)["error"]["code"], "FLOOD_WAIT")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "outcome_unknown")

    def test_throttled_write_does_not_consume_or_grant_review(self):
        self.start_server()
        cmd = ("--agent", "--account", "home", "send", "@example", "hello")
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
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
