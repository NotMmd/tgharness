import tempfile
import unittest
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from tgharness.core import limits
from tgharness.core.errors import HarnessError


class Limits(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "alias.session"

    def test_rolling_and_tiers(self):
        gate = limits
        with patch.object(gate, "now", return_value=1000) as clock:
            for _ in range(30):
                gate.reserve(self.path, "read")
            with self.assertRaises(HarnessError) as err:
                gate.reserve(self.path, "read")
            self.assertEqual(err.exception.payload()["retry_after"], 60)
            self.assertEqual(err.exception.code, "LOCAL_RATE_LIMIT")
            gate.reserve(self.path, "write")
            gate.reserve(self.path.with_name("other.session"), "read")
            gate.set_tier(self.path, True)
            for _ in range(30):
                gate.reserve(self.path, "read")
            with self.assertRaises(HarnessError):
                gate.reserve(self.path, "read")
            clock.return_value = 1060
            gate.reserve(self.path, "read")
            self.assertFalse(self.path.exists())

    def test_direct_share_and_explicit_override(self):
        with patch.object(limits, "now", return_value=100):
            for _ in range(12):
                limits.reserve(self.path, "read", direct=True)
            with self.assertRaises(HarnessError) as blocked:
                limits.reserve(self.path, "read", direct=True)
            self.assertEqual(blocked.exception.payload()["bucket"], "direct")
            limits.reserve(self.path, "read", direct=True, skip=True)
            with self.assertRaises(HarnessError):
                limits.reserve(self.path, "read", direct=True)
            for _ in range(18):
                limits.reserve(self.path, "read")
            with self.assertRaises(HarnessError):
                limits.reserve(self.path, "read")

    def test_cold_burst_has_one_tier_probe_then_recovers(self):
        with patch.object(limits, "now", return_value=100) as clock:
            self.assertTrue(limits.reserve(self.path, "read"))
            self.assertFalse(limits.reserve(self.path, "read"))
            clock.return_value = 120
            self.assertTrue(limits.reserve(self.path, "read"))
            limits.set_tier(self.path, True)
            self.assertFalse(limits.reserve(self.path, "read"))
            clock.return_value = 421
            self.assertTrue(limits.reserve(self.path, "read"))

    def test_bad_storage_fails_closed(self):
        (self.path.parent / ".tgharness-limits").symlink_to(self.path.parent, target_is_directory=True)
        with self.assertRaises(HarnessError) as denied:
            limits.reserve(self.path, "read", skip=True)
        self.assertEqual(denied.exception.code, "LIMIT_STORAGE")

    def test_concurrent_writes(self):
        def write(_):
            try:
                limits.reserve(self.path, "write")
                return True
            except HarnessError as exc:
                self.assertEqual(exc.code, "LOCAL_RATE_LIMIT")
                return False
        with ThreadPoolExecutor(2) as executor:
            self.assertEqual(sum(executor.map(write, range(20))), 10)

    def test_server_wait_survives_bypass_and_isolation(self):
        with patch.object(limits, "now", return_value=100) as clock:
            limits.freeze(self.path, 17)
            limits.freeze(self.path, 2)
            clock.return_value = 101.5
            with self.assertRaises(HarnessError) as blocked:
                limits.reserve(self.path, "write", skip=True)
            self.assertEqual(blocked.exception.code, "FLOOD_WAIT")
            self.assertEqual(blocked.exception.payload()["retry_after"], 16)
            limits.reserve(self.path.with_name("other.session"), "read")
            clock.return_value = 117
            limits.reserve(self.path, "read")
