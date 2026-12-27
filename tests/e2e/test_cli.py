"""Process-level CLI tests. Only the Telegram boundary is synthetic."""

import json
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 20


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.config = self.home / "test.yaml"
        # Relative to the private cwd to stay below AF_UNIX path limits.
        self.socket = self.home / "ipc.sock"
        self.options: dict[str, Any] = dict(
            cwd=self.home,
            env={
                "HOME": str(self.home),
                "TMPDIR": str(self.home),
                "XDG_CONFIG_HOME": str(self.home / "config"),
                "XDG_DATA_HOME": str(self.home / "data"),
                "XDG_RUNTIME_DIR": str(self.home),
                "TGHARNESS_CONFIG": str(self.config),
                "TGHARNESS_WORKDIR": str(self.home / "sessions"),
                "TGHARNESS_DOWNLOAD_DIR": str(self.home / "downloads"),
                "TGHARNESS_IPC_SOCKET": self.socket.name,
                "TGHARNESS_IPC_TIMEOUT": "5",
            },
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            encoding="utf-8",
        )
        self.cli = [sys.executable, "-I", str(ROOT / "tests/support/fake_telegram.py")]

    def invoke(self, *args, code=0):
        result = subprocess.run([*self.cli, *args], timeout=TIMEOUT, **self.options)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        response = json.loads(result.stdout)
        self.assertEqual(set(response), {"ok", "data", "error", "meta"})
        self.assertIs(response["ok"], code == 0)
        return response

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

    def configure(self):
        self.config.write_text(
            "telegram:\n  api_id: 1\n  api_hash: synthetic\n  default_account: home\n"
            "  accounts:\n    home: {}\n    work: {session_name: office}\n"
            "harness:\n  pretty_json: false\n",
            encoding="utf-8",
        )

    def start_server(self):
        server = subprocess.Popen([*self.cli, "serve"], **self.options)
        self.addCleanup(self.stop_server, server)
        assert server.stdout is not None
        self.assertTrue(select.select([server.stdout], [], [], TIMEOUT)[0], "no ready event")
        ready = json.loads(server.stdout.readline())
        self.assertEqual(ready["data"]["status"], "ready")
        self.assertEqual(ready["data"]["startup"], {"home": None, "work": None})
        self.assertTrue(self.socket.is_socket())
        self.assertEqual(self.socket.stat().st_mode & 0o777, 0o600)

    def stop_server(self, server):
        server.send_signal(signal.SIGINT)
        try:
            out, err = server.communicate(timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            server.kill()
            server.communicate()
            self.fail("serve did not shut down")
        self.assertIn(server.returncode, (0, 130), (out, err))
        self.assertEqual(err, "")
        self.assertFalse(self.socket.exists())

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
