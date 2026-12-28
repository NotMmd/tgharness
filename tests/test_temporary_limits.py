import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tgharness.core import limits
from tgharness.core.errors import HarnessError


CAPS = dict(read=15, write=5, connections=6, per_chat=2, burst=2, parallel=1)
PROFILE = {"profile": "conservative", "ttl": "30m"}


class TemporaryLimits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "alias.session"
        clock = patch.object(limits, "now", return_value=1000.25)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def test_public_profile_and_schema_pattern(self):
        self.assertEqual(limits.PROFILES, {"conservative": CAPS})
        for unit, maximum in (("s", 59), ("m", 59), ("h", 24)):
            for n in range(100):
                self.assertEqual(bool(re.search(limits.TTL_PATTERN, f"{n}{unit}")), 1 <= n <= maximum)
        for bad in ("1s\n", "01m", "١s", "1.5h", "1M", " 1s", "1m1s", "1h ", "1d", "+1m"):
            self.assertIsNone(re.search(limits.TTL_PATTERN, bad), bad)

    def test_overlay_survives_restart_and_expires_at_deadline(self):
        self.assertIn("temporary", limits.status(self.path))
        baseline = {**limits.DEFAULTS, "read": 8, "wait_ms": 71}
        limits.configure(self.path, {"read": 8, "wait_ms": 71})
        doc = limits.configure(self.path, PROFILE)
        self.assertEqual(doc["configured"], baseline)
        self.assertEqual(doc["effective"], {**CAPS, "read": 8, "wait_ms": 71})
        self.assertEqual(doc["temporary"], dict(profile="conservative", expires_at=2800.25,
                                                remaining_seconds=1800))
        self.assertIsNone(limits.status(self.path.with_name("other.session"))["temporary"])
        code = ("import json, sys; from pathlib import Path; from tgharness.core import limits; "
                "limits.now = lambda: 2800; print(json.dumps(limits.status(Path(sys.argv[1]))))")
        restarted = json.loads(subprocess.check_output([sys.executable, "-I", "-c", code, self.path]))
        self.assertEqual(restarted["temporary"], {**doc["temporary"], "remaining_seconds": 1})
        self.assertEqual(restarted["effective"], doc["effective"])
        self.clock.return_value = 2800.25
        expired = limits.status(self.path)
        self.assertIsNone(expired["temporary"])
        self.assertEqual(expired["effective"], baseline)
        self.assertEqual(expired["configured"], baseline)

    def test_profile_bounds_admission_and_preserves_prior_usage(self):
        limits.reserve(self.path, "read", cost=10, direct=True)
        limits.charge_chat(self.path, 42)
        doc = limits.configure(self.path, {**PROFILE, "ttl": "1s"})
        self.assertEqual(doc["remaining"], dict(read=5, write=5, burst=1, connections=5))
        with self.assertRaises(limits.PageOverBudget) as err:
            limits.reserve(self.path, "read", cost=16)
        self.assertEqual(err.exception.cap, 15)
        with self.assertRaises(limits.Throttled) as err:
            limits.reserve(self.path, "write", extra_reads=6)
        self.assertEqual(err.exception.details["bucket"], "read")
        limits.reserve(self.path, "write", cost=5, extra_reads=5)
        limits.charge_chat(self.path, 42)
        with self.assertRaises(limits.Throttled) as err:
            limits.charge_chat(self.path, 42)
        self.assertEqual(err.exception.details["bucket"], "per_chat")
        self.assertEqual(limits.blockers(self.path, 42),
                         dict(read_limit=60, write_limit=60, burst_limit=1, per_chat_limit=60))
        self.clock.return_value += 1
        limits.charge_chat(self.path, 42)
        limits.reserve(self.path, "read")
        self.assertEqual(limits.status(self.path)["remaining"], dict(read=14, write=5, connections=11, burst=1))

    def test_only_exact_modes_are_accepted_and_invalid_edits_are_atomic(self):
        active = limits.configure(self.path, PROFILE)
        invalid = [{"profile": "conservative"}, {"ttl": "1m"}, {**PROFILE, "profile": "other"},
                   {**PROFILE, "profile": []}, {**PROFILE, "read": 3}, {**PROFILE, "reset": True},
                   {**PROFILE, "clear_profile": True}, {"clear_profile": True, "read": 4},
                   {"clear_profile": True, "reset": True}, {"clear_profile": 1},
                   {"clear_profile": False}, {"reset": 1}, None, []]
        invalid.extend({**PROFILE, "ttl": ttl} for ttl in (
            "", "0m", "01s", "60s", "60m", "25h", "١s", "1m\n", "1 h", "-1s", 1, True, None, []))
        for changes in invalid:
            with self.subTest(changes=changes):
                with self.assertRaises(HarnessError) as err:
                    limits.configure(self.path, changes)
                self.assertEqual(err.exception.code, "INVALID_ARGUMENT")
                self.assertEqual(limits.status(self.path), active)

    def test_latest_baseline_replacement_clear_and_reset(self):
        limits.reserve(self.path, "read", cost=2)
        limits.configure(self.path, PROFILE)
        self.clock.return_value += 1
        doc = limits.configure(self.path, {"read": 12, "write": 11, "wait_ms": 0})
        self.assertEqual(doc["temporary"]["remaining_seconds"], 1799)
        self.assertEqual(doc["effective"], {**CAPS, "read": 12, "wait_ms": 0})
        baseline = {**limits.DEFAULTS, "read": 12, "write": 11, "wait_ms": 0}
        self.assertEqual(doc["configured"], baseline)
        replacement = limits.configure(self.path, {**PROFILE, "ttl": "24h"})
        self.assertEqual(replacement["temporary"]["remaining_seconds"], 86400)
        cleared = limits.configure(self.path, {"clear_profile": True})
        self.assertIsNone(cleared["temporary"])
        self.assertEqual(cleared["effective"], baseline)
        self.assertEqual(cleared["remaining"]["read"], 10)
        limits.configure(self.path, PROFILE)
        reset = limits.configure(self.path, {"reset": True})
        self.assertIsNone(reset["temporary"])
        self.assertEqual(reset["configured"], limits.DEFAULTS)
        self.assertEqual(reset["remaining"]["read"], 28)

    def test_recovery_scales_capped_policy_and_cooldown_survives_changes(self):
        limits.freeze(self.path, 30)
        for changes in (PROFILE, {"clear_profile": True}, PROFILE, {"reset": True},
                        {"write": 4}, {**PROFILE, "ttl": "1m"}):
            doc = limits.configure(self.path, changes)
            self.assertEqual(doc["cooldown_seconds"], 30)
            with self.assertRaises(limits.ServerWait):
                limits.reserve(self.path, "read", skip=True)
            with self.assertRaises(limits.ServerWait):
                limits.charge_chat(self.path, 42, skip=True)
        self.clock.return_value += 30
        doc = limits.status(self.path)
        self.assertEqual(doc["effective"], dict(read=7, write=2, connections=3, per_chat=1,
                                                burst=1, parallel=1, wait_ms=1000))
        with self.assertRaises(limits.PageOverBudget) as err:
            limits.reserve(self.path, "read", cost=8)
        self.assertEqual(err.exception.cap, 7)
        self.clock.return_value += 30
        doc = limits.status(self.path)
        self.assertIsNone(doc["temporary"])
        self.assertEqual(doc["recovery_seconds"], 270)
        self.assertEqual(doc["effective"]["read"], 16)
        self.assertEqual(doc["configured"]["write"], 4)

    def test_malformed_overlay_fails_closed(self):
        limits.configure(self.path, PROFILE)
        ledger, = (self.path.parent / ".tgharness-limits").glob("*.json")
        valid = json.loads(ledger.read_bytes())["temporary"]
        self.assertEqual(valid, dict(profile="conservative", expires_at=2800.25))
        malformed = [None, [], {}, {**valid, "profile": "other"}, {**valid, "profile": []},
                     {**valid, "wait_ms": 500}, {"profile": "conservative"}]
        malformed.extend({**valid, "expires_at": n} for n in (
            True, "2800", 0, -1, float("nan"), float("inf"), 10**500, self.clock.return_value + 86401))
        for bad in malformed:
            with self.subTest(bad=bad):
                ledger.write_text(json.dumps({"temporary": bad}))
                for check in (lambda: limits.status(self.path), lambda: limits.blockers(self.path, 42),
                              lambda: limits.reserve(self.path, "read", skip=True),
                              lambda: limits.charge_chat(self.path, 42, skip=True)):
                    with self.assertRaises(HarnessError) as err:
                        check()
                    self.assertEqual(err.exception.code, "LIMIT_STORAGE")

    def test_parallel_and_burst_keep_queue_budget_until_expiry(self):
        limits.configure(self.path, {"wait_ms": 75})
        with limits.reserve(self.path, "read", acquire=True):
            limits.configure(self.path, {**PROFILE, "ttl": "1s"})
            with self.assertRaises(limits.Throttled) as err:
                limits.reserve(self.path, "read", acquire=True)
            self.assertEqual(err.exception.details["bucket"], "parallel")
            self.assertEqual(err.exception.queue_ms, 75)
            limits.reserve(self.path, "read")
            with self.assertRaises(limits.Throttled) as err:
                limits.reserve(self.path, "read")
            self.assertEqual(err.exception.details["bucket"], "burst")
            self.assertEqual(err.exception.queue_ms, 75)
            self.clock.return_value += 1
            with limits.reserve(self.path, "read", acquire=True):
                self.assertEqual(limits.status(self.path)["remaining"]["read"], 27)

    def test_direct_and_write_caps_do_not_refund_or_charge_rejections(self):
        limits.configure(self.path, PROFILE)
        for _ in range(5):
            limits.reserve(self.path, "write", direct=True)
            self.clock.return_value += 1
        with self.assertRaises(limits.Throttled) as err:
            limits.reserve(self.path, "write", direct=True)
        self.assertEqual(err.exception.details["bucket"], "write")
        limits.reserve(self.path, "read", direct=True)
        with self.assertRaises(limits.Throttled) as err:
            limits.reserve(self.path, "read", direct=True)
        self.assertEqual(err.exception.details["bucket"], "direct")
        limits.reserve(self.path, "write", direct=True, skip=True)
        doc = limits.configure(self.path, {"clear_profile": True})
        self.assertEqual(doc["remaining"], dict(read=29, write=5, connections=6, burst=2))
