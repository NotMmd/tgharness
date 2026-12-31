import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tgharness.core import limits
from tgharness.core.errors import HarnessError
from tgharness.core.history import _cursor, cursor_scope


class PageCorrection(unittest.TestCase):
    def test_admission_keeps_effective_cap_private(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(limits, "now", return_value=1000) as clock:
            path = Path(folder) / "alias.session"
            limits.configure(path, {"read": 7})
            limits.reserve(path, "read")
            limits.freeze(path, 10)
            clock.return_value += 10
            before = limits.status(path)
            with self.assertRaises(HarnessError) as caught:
                limits.reserve(path, "read", cost=4, direct=True)
            self.assertEqual(limits.status(path), before)
            error = caught.exception
            self.assertEqual(error.code, "PAGE_OVER_BUDGET")
            self.assertIsInstance(error, limits.PageOverBudget)
            self.assertEqual(error.cap, 3)  # effective, not configured (7) or remaining (2)
            self.assertIs(type(error.cap), int)
            self.assertEqual(set(error.payload()), {"type", "code", "message", "next_action", "retryable"})
            self.assertFalse(error.retryable)
            self.assertNotRegex(error.next_action.lower(), "reduce|lower|scan_limit|bypass|no-rate-limit")
            with self.assertRaises(limits.Throttled):
                limits.reserve(path, "read", cost=3)

    def test_history_limit_preserves_cursor_scope(self):
        args = dict(chat_id=-77, min_id=10, max_id=900, reverse=True, view="brief", refs=True, limit=401)
        scope = cursor_scope("alias", args)
        args["cursor"] = _cursor(scope, 33)
        original = args.copy()
        for cap in range(1, 5):
            correction = limits.page_correction("history", args, cap)
            self.assertEqual(correction, {"limit": cap * 100})
            self.assertEqual(args, original)
            corrected = {**args, **correction}
            self.assertEqual(cursor_scope("alias", corrected), scope)
            self.assertEqual(limits.cost("history", corrected), cap)
            self.assertLess(cap, limits.cost("history", args))

    def test_history_rejects_nonresumable_invalid_or_unnecessary_changes(self):
        args = {"chat_id": 55, "limit": 101}
        for options in ({"is_scheduled": True}, {"limit": 100}, {"limit": 1001}, {"limit": 101.0},
                        {"limit": True}, {"ref": "t.me/example/8?comment=2"}):
            with self.subTest(options=options):
                self.assertEqual(limits.page_correction("history", {**args, **options}, 1), {})
        for cap in (True, 1.0, 0, -1, 2):
            with self.subTest(cap=cap):
                self.assertEqual(limits.page_correction("history", args, cap), {})

    def test_dialog_scan_is_per_folder_and_keeps_result_limit(self):
        for command, args, cap, expected in (
            ("dialogs", {"view": "brief", "limit": 100, "scan_limit": None}, 1, 100),
            ("unread", {}, 1, 100),
            ("dialogs", {"scan_limit": 301, "cursor": None, "chat_type": "private"}, 3, 300),
            ("unread", {"folder": "archive", "scan_limit": 2000}, 19, 1900),
            ("dialogs", {"folder": "all"}, 3, 100),
            ("unread", {"folder": "all", "scan_limit": 2000}, 6, 300),
        ):
            with self.subTest(command=command, args=args):
                original = args.copy()
                correction = limits.page_correction(command, args, cap)
                self.assertEqual(correction, {"scan_limit": expected})
                self.assertEqual(args, original)
                self.assertLessEqual(limits.cost(command, {**args, **correction}), cap)
                self.assertGreater(limits.cost(command, args), cap)
                self.assertGreater(limits.cost(command, dict(args, scan_limit=expected + 1)), cap)

    def test_no_cursor_or_legacy_dialog_format_change(self):
        for command in ("dialogs", "unread"):
            for cursor in ("p1.20.opaque", ""):
                with self.subTest(command=command, cursor=cursor):
                    args = {"scan_limit": 500, "cursor": cursor}
                    self.assertEqual(limits.page_correction(command, args, 1), {})
        legacy = dict(limit=20, scan_limit=None, folder=None, pinned_only=False, chat_type=None)
        self.assertEqual(limits.page_correction("dialogs", legacy, 1), {})

    def test_no_invalid_or_unaffordable_scan(self):
        for args in ({"folder": "all"}, {"folder": "unknown"}, {"scan_limit": 100},
                     {"scan_limit": 2001}, {"scan_limit": 0}, {"scan_limit": 200.0}, {"limit": 101}):
            with self.subTest(args=args):
                self.assertEqual(limits.page_correction("unread", args, 1), {})

    def test_no_guess_for_other_operations_or_wrappers(self):
        for command in ("search", "search_global", "members", "inbox", "changes", "agent_write", "mcp_read"):
            with self.subTest(command=command):
                args = {"limit": 100, "scan_limit": 200, "rpc_limit": 5, "op": "history", "inputs": {"limit": 301}}
                self.assertEqual(limits.page_correction(command, args, 1), {})
