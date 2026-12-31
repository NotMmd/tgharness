"""Accounting invariants independent of optional vocabulary downloads."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tgharness.core import budget
from tgharness.core.errors import HarnessError


class ByteCounter:
    # Deterministic test double only, never a production tokenizer.
    name = "test"

    @staticmethod
    def encode_ordinary(text):
        return text.encode("utf-8")


def size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


class Budgets(unittest.TestCase):
    def setUp(self):
        self.result = {"ok": True, "error": None,
                       "data": [{"sender_id": "7", "text": "سلام 👋"},
                                {"sender_id": "8", "text": "second" * 300}],
                       "meta": {"operation": "history", "request_id": "one", "collected": 2,
                                "_page_ids": [8, 7], "_page_scope": ("work", 202, 123), "senders": {"7": {"name": "A"}, "8": {"name": "B"}},
                                "truncated": False, "has_more": False, "next_cursor": None}}

    def fit(self, limit, **extra):
        return budget.fit(self.result, dict(chat_id=123, max_tokens=limit, **extra), "work", ByteCounter(), "ipc")

    def test_exact_boundary_full_and_prefix(self):
        original = copy.deepcopy(self.result)
        needed = size(self.fit(4000))
        full = self.fit(needed)
        self.assertEqual(full["meta"]["tokens"], needed)
        self.assertEqual(size(full), needed)
        self.assertEqual(full["data"], original["data"])
        small = self.fit(needed - 1)
        self.assertEqual(small["data"], original["data"][:1])
        self.assertEqual(small["meta"]["senders"], {"7": {"name": "A"}})
        self.assertTrue(small["meta"]["next_cursor"].startswith("h1.8."))
        self.assertEqual(self.result, original)
        one = size(self.fit(800))
        self.assertEqual(size(self.fit(one)), one)
        with self.assertRaises(HarnessError) as err:
            self.fit(one - 1)
        self.assertEqual(err.exception.code, "ITEM_TOO_LARGE")

    def test_scheduled_and_empty(self):
        first = self.fit(750, is_scheduled=True)
        self.assertTrue(first["meta"]["has_more"])
        self.assertIsNone(first["meta"]["next_cursor"])
        self.assertIn("cannot resume", first["meta"]["warning"])
        self.result["data"] = []
        self.result["meta"] = {"_page_ids": [], "_page_scope": None, "collected": 0}
        with self.assertRaises(HarnessError) as err:
            self.fit(1)
        self.assertEqual(err.exception.code, "BUDGET_TOO_SMALL")

    def test_invalid_or_unavailable_never_falls_back_to_network(self):
        for name in ("../x", "gpt", "unknown"):
            with self.assertRaises(HarnessError) as err:
                budget.encoding(name)
            self.assertEqual(err.exception.code, "INVALID_ARGUMENT")
        with TemporaryDirectory() as tmp, patch.object(budget, "ROOT", Path(tmp)):
            budget._load.cache_clear()
            for invalid in (None, b"corrupt"):
                if invalid:
                    (Path(tmp) / "o200k_base.json").write_bytes(invalid)
                with self.assertRaises(HarnessError) as err:
                    budget.encoding("o200k_base")
                self.assertEqual(err.exception.code, "TOKENIZER_UNAVAILABLE")

    def test_actual_encoding_boundary_when_prepared(self):
        for name in budget.DIGESTS:
            if not (budget.ROOT / (name + ".json")).exists():
                continue
            with self.subTest(encoding=name):
                enc = budget.encoding(name)
                self.result["data"][1]["text"] = "فارسی <|endoftext|> 🌐" * 90
                def render(cap):
                    return budget.fit(self.result, {"max_tokens": cap, "chat_id": 123}, "work", enc, "direct")
                needed = render(8000)["meta"]["tokens"]
                exact = render(needed)
                self.assertEqual(len(exact["data"]), 2)
                self.assertEqual(len(render(needed - 1)["data"]), 1)
                self.assertEqual(len(enc.encode(json.dumps(exact, ensure_ascii=False, separators=(",", ":")),
                                                disallowed_special=())), needed)
