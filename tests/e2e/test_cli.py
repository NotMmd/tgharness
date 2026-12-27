import subprocess
import sys

from .base import OfflineCase, TIMEOUT


class CliTests(OfflineCase):
    def test_invalid_arguments_stay_on_stderr(self):
        result = subprocess.run(
            [sys.executable, "-I", "-m", "tgharness.cli", "history", "--limit", "oops"],
            timeout=TIMEOUT, **self.options,
        )
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")
        self.assertIn("--limit", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    def test_empty_home_does_not_prompt(self):
        result = self.invoke("--direct", "--request-id", "first", "me", code=1)
        self.assertIsNone(result["data"])
        self.assertIn("setup", result["error"]["message"])
        self.assertEqual(result["meta"]["request_id"], "first")
        self.assertFalse(self.config.exists())
        self.assertFalse(list(self.home.rglob("*.session*")))

    def test_ipc_selects_the_requested_account(self):
        self.configure()
        self.start_server()
        result = self.invoke("--account", "work", "--request-id", "two", "me")
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["meta"]["account"], "work")
        self.assertEqual(result["meta"]["request_id"], "two")
        self.assertEqual(result["data"]["username"], "office")
        other = self.invoke("--compact", "me")
        self.assertEqual(other["meta"]["transport"], "ipc")
        self.assertEqual(other["data"]["username"], "home")
        self.assertFalse(list(self.home.rglob("*.session*")))

    def test_unknown_account_does_not_use_default(self):
        self.configure()
        result = self.invoke("--account", "missing", "me", code=1)
        self.assertIsNone(result["data"])
        self.assertIn("missing", result["error"]["message"])

    def test_batch_preserves_order_and_deduplicates(self):
        self.configure()
        result = self.invoke("--direct", "--accounts", "work,home,work", "me")
        self.assertEqual(result["meta"]["success_count"], 2)
        self.assertEqual(result["meta"]["failure_count"], 0)
        self.assertEqual(
            [(row["account"], row["data"]["username"]) for row in result["data"]["results"]],
            [("work", "office"), ("home", "home")],
        )

    def test_direct_history(self):
        self.configure()
        result = self.invoke(
            "--direct", "--account", "work", "--request-id", "one",
            "history", "-10042", "--limit", "1",
        )
        self.assertEqual(result["meta"]["transport"], "direct")
        self.assertEqual(result["meta"]["request_id"], "one")
        self.assertEqual(result["meta"]["account"], "work")
        self.assertEqual(len(result["data"]), 1)
        self.assertEqual(result["data"][0]["chat"]["id"], -10042)
        self.assertEqual(result["data"][0]["text"], "می‌رسیم 👋")

    def test_machine_parser_error_does_not_echo_values(self):
        result = self.invoke("--json", "--request-id", "bad", "history", "42", "--limit", "private", code=2)
        self.assertEqual(result["meta"]["request_id"], "bad")
        self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertNotIn("private", str(result))
        self.assertIn("--limit", result["error"]["message"])
