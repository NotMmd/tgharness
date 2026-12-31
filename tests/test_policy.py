import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from tgharness.core import review
from tgharness.core.errors import HarnessError


class PolicyTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.cfg = SimpleNamespace(config_path=Path(home.name) / "accounts.yaml")
        self.effect = dict(operation="send", account="work", sender_id="202", target="@example",
                           chat_id="-55", topic=7, reply_to=42, text="original", silent=False)
        self.plan = review.preview(self.cfg, self.effect)
        self.key = self.plan["plan_id"]

    def assert_code(self, code, fn, *args):
        with self.assertRaises(HarnessError) as caught:
            fn(self.cfg, self.key, *args)
        self.assertEqual(caught.exception.code, code)

    def test_consent_cannot_be_supplied_in_payload(self):
        self.assertTrue(hasattr(review, "claim"))
        self.assert_code("APPROVAL_REQUIRED", review.claim, dict(self.effect, approved=True))
        self.assert_code("APPROVAL_REQUIRED", review.claim, self.effect)
        review.grant(self.cfg, self.key, self.effect)
        for field in self.effect:
            with self.subTest(field):
                self.assert_code("SCOPE_CHANGED", review.claim, {**self.effect, field: "changed"})
        review.claim(self.cfg, self.key, self.effect)
        self.assert_code("ALREADY_CLAIMED", review.claim, self.effect)
        self.assertEqual(review.status(self.cfg, self.key)["status"], "outcome_unknown")
        self.assertNotIn("original", str(review.status(self.cfg, self.key)))

    def test_expired_preview_no_longer_blocks_other_accounts(self):
        other = dict(self.effect, account="other", sender_id="303")
        with patch.object(review, "MAX_PLANS", 1), patch.object(review.time, "time", return_value=self.plan["expires_at"]):
            self.assertEqual(review.preview(self.cfg, other)["status"], "pending")
            self.assert_code("UNKNOWN_PLAN", review.status)

    def test_expired_preview_no_longer_blocks_auto(self):
        other = dict(self.effect, account="other", sender_id="303")
        with patch.object(review, "MAX_PLANS", 1), patch.object(review.time, "time", return_value=self.plan["expires_at"]), \
                patch("tgharness.core.policy.require_delegation", return_value=SimpleNamespace(expected_id=303)):
            review.claim(self.cfg, "a" * 32, other, automatic=True)
            self.assertEqual(review.status(self.cfg, "a" * 32)["status"], "outcome_unknown")

    def test_receipt_read_concurrent_with_writer(self):
        with review._ledger(self.cfg) as db:
            db.execute("UPDATE plans SET state='approved' WHERE id=?", (self.key,))
            self.assertEqual(review.status(self.cfg, self.key)["status"], "pending")
        self.assertEqual(review.status(self.cfg, self.key)["status"], "approved")
        with patch.object(review.time, "time", return_value=self.plan["expires_at"]) as now:
            self.assertEqual(review.status(self.cfg, self.key)["status"], "expired")
            now.return_value += review.RETENTION
            self.assert_code("UNKNOWN_PLAN", review.status)

    def test_expired_even_after_approval(self):
        review.grant(self.cfg, self.key, self.effect)
        with patch.object(review.time, "time", return_value=self.plan["expires_at"]):
            self.assert_code("PLAN_EXPIRED", review.claim, self.effect)
            self.assertEqual(review.status(self.cfg, self.key)["status"], "expired")

    def test_atomic_claim_across_connections(self):
        review.grant(self.cfg, self.key, self.effect)
        def take(_):
            try:
                review.claim(self.cfg, self.key, self.effect)
                return "won"
            except HarnessError as exc:
                return exc.code
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(take, range(2)), ["won", "ALREADY_CLAIMED"])
