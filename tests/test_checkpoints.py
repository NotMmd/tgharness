import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tgharness.core import checkpoints as cp
from tgharness.core.errors import HarnessError


class Checkpoints(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.scope = cp.digest("a")
        self.page = dict(low=3, end=5, high=9, ids=cp.digest(4, 5))

    def test_concurrent_stage_ack_and_stale_after_reset(self):
        def stage(_):
            return cp.state(self.root, self.scope, "stage", page=self.page)

        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(stage, range(2))
            self.assertEqual(a, b)
            receipt = a["pending"]["ack"]
            with self.assertRaises(HarnessError):
                cp.state(self.root, self.scope, "stage", page=dict(self.page, end=6))
            c, d = pool.map(lambda _: cp.state(self.root, self.scope, "ack", key=receipt), range(2))
            self.assertEqual(c, d)
            self.assertEqual(c["pos"], 5)
        with self.assertRaises(HarnessError):
            cp.state(self.root, self.scope, "forget", key=a["version"])
        cp.state(self.root, self.scope, "forget", key=c["version"])
        self.assertNotEqual(stage(0)["pending"]["ack"], receipt)
        with self.assertRaises(HarnessError):
            cp.state(self.root, self.scope, "ack", key=receipt)

    @patch.object(cp, "CAPACITY", 1)
    def test_expiry_and_capacity_no_eviction(self):
        other = cp.digest("b")
        staged = cp.state(self.root, self.scope, "stage", page=self.page)
        with self.assertRaises(HarnessError):
            cp.state(self.root, other, "stage", page=self.page)
        self.assertEqual(cp.state(self.root, self.scope), staged)
        with patch.object(cp.time, "time", return_value=staged["expires"]):
            self.assertIsNone(cp.state(self.root, self.scope))
            cp.state(self.root, other, "stage", page=self.page)
        self.assertIsNone(cp.state(self.root, self.scope))
        ledger = self.root / ".tgharness-checkpoints" / "streams.json"
        self.assertEqual(ledger.stat().st_mode & 0o777, 0o600)
        self.assertLess(ledger.stat().st_size, 512)

    def test_portable_scope_and_integrity(self):
        value = cp.cursor(self.scope, 3, 5)
        self.assertEqual(cp.position(self.scope, value), (3, 5))
        for key, token in [(cp.digest("b"), value), (self.scope, value.replace(".3.", ".4."))]:
            with self.assertRaises(HarnessError):
                cp.position(key, token)
