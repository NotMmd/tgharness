"""Process-level CLI tests. Only the Telegram boundary is synthetic."""

import json
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
TIMEOUT = 20


class OfflineCase(unittest.TestCase):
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

    def approve(self, key, *, code=0):
        """Exercise the real local prompt on a private PTY for a synthetic action."""
        import os
        import pty
        master, slave = pty.openpty()
        try:
            options = {**self.options, "stdin": slave, "stdout": slave, "stderr": slave}
            with subprocess.Popen([*self.cli, "approve", key], **options) as process:
                try:
                    display = b""
                    while b"To approve once type " not in display:
                        self.assertTrue(select.select([master], [], [], 5)[0], display)
                        display += os.read(master, 8192)
                    self.assertIn(b'"sender_id"', display)
                    os.write(master, (key[-8:] + "\n").encode())
                    self.assertEqual(process.wait(timeout=TIMEOUT), code)
                finally:
                    if process.poll() is None:
                        process.kill()
        finally:
            os.close(master)
            os.close(slave)

    def configure(self):
        self.config.write_text(
            "telegram:\n  api_id: 1\n  api_hash: synthetic\n  default_account: home\n"
            "  accounts:\n    home: {}\n    work: {session_name: office}\n"
            "harness:\n  pretty_json: false\n",
            encoding="utf-8",
        )

    def assert_handler(self, expected):
        log = self.home / "handlers"
        end = time.monotonic() + 5
        while time.monotonic() < end:
            if log.exists() and expected in log.read_text().splitlines():
                return
            time.sleep(0.02)
        self.fail(f"missing handler transition {expected}")

    def start_server(self, *, work_error=None, expected_startup=None, events=None):
        flags = ["--events", events] if events else []
        server = subprocess.Popen([*self.cli, "serve", *flags], **self.options)
        self.addCleanup(self.stop_server, server)
        assert server.stdout is not None
        self.assertTrue(select.select([server.stdout], [], [], TIMEOUT)[0], "no ready event")
        ready = json.loads(server.stdout.readline())
        self.assertEqual(ready["data"]["status"], "ready")
        self.assertEqual(ready["data"]["startup"], expected_startup or {"home": None, "work": work_error})
        self.assertTrue(self.socket.is_socket())
        self.assertEqual(self.socket.stat().st_mode & 0o777, 0o600)
        return server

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
