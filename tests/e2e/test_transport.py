import time

from .base import OfflineCase


class TransportTests(OfflineCase):
    def test_timeout_does_not_repeat_write(self):
        self.configure()
        self.start_server()
        cmd = ("--agent", "--account", "work", "--request-id", "r1", "send", "@example", "delayed")
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        self.options["env"]["TGHARNESS_IPC_TIMEOUT"] = "0.15"
        try:
            result = self.invoke(*cmd, "--execute", key, code=1)
        finally:
            self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])
        self.assertEqual(result["error"]["code"], "OUTCOME_UNKNOWN")
        self.assertFalse(result["error"]["retryable"])
        self.assertEqual(result["error"]["suggested_action"], {"op": "receipt", "input": {"plan_id": key}})
        self.assertEqual(result["meta"]["request_id"], "r1")
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["data"]["status"], "outcome_unknown")
        self.options["env"]["TGHARNESS_IPC_TIMEOUT"] = "5"
        self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "ALREADY_CLAIMED")
        # The fake send takes 0.6s. A fresh CLI may now beat the daemon's readback.
        # Observe the receipt only; never replay the write while waiting for verification.
        deadline = time.monotonic() + 2
        status = self.invoke("receipt", key)["data"]["status"]
        while status == "outcome_unknown" and time.monotonic() < deadline:
            time.sleep(0.05)
            status = self.invoke("receipt", key)["data"]["status"]
        self.assertEqual(status, "verified")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])

    def test_active_server_blocks_second_owner(self):
        self.configure()
        self.start_server()
        result = self.invoke("--direct", "me", code=1)
        self.assertEqual(result["error"]["code"], "SESSION_BUSY")
        self.assertEqual(self.invoke("me")["meta"]["transport"], "ipc")

    def test_no_socket_allows_direct(self):
        self.configure()
        self.assertEqual(self.invoke("me")["meta"]["transport"], "direct")

    def test_large_ipc_responses(self):
        self.configure()
        self.start_server()
        result = self.invoke("history", "70000")
        self.assertEqual(len(result["data"][0]["text"]), 70000)
        self.assertEqual(result["meta"]["transport"], "ipc")
        error = self.invoke("--request-id", "cap", "history", "2200000", code=1)
        self.assertEqual(error["error"]["code"], "FRAME_TOO_LARGE")
        self.assertEqual(error["meta"]["request_id"], "cap")
