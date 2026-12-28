"""Check fork loading in fresh CLI processes without timing thresholds."""

import json
import subprocess

from .base import OfflineCase, TIMEOUT


class FakeStartup(OfflineCase):
    def traced(self, transport, *args):
        account = [] if args[0] == "receipt" else ["--account", "work"]
        result = subprocess.run(
            [*self.cli[:-1], "-X", "importtime", self.cli[-1],
             *account, "--request-id", "startup", *args],
            timeout=TIMEOUT, **self.options,
        )
        self.assertEqual(result.returncode, 0, (result.stdout, result.stderr[-1000:]))
        response = json.loads(result.stdout)
        self.assertTrue(response["ok"])
        if account:
            self.assertEqual(response["meta"]["account"], "work")
        self.assertEqual(response["meta"]["request_id"], "startup")
        self.assertEqual(response["meta"]["transport"], transport)
        modules = set()
        for line in result.stderr.splitlines():
            self.assertTrue(line.startswith("import time:"), line)
            modules.add(line.rsplit("|", 1)[-1].strip())
        self.assertIn("tgharness.cli", modules)
        self.assertEqual("pyrogram.client" in modules, transport == "direct")
        return response["data"]

    def test_only_session_owner_loads_fork(self):
        self.configure()
        self.assertEqual(self.traced("local", "limits")["remaining"]["read"], 30)
        # No socket: the very same lazy launcher must handle direct fallback.
        row, = self.traced("direct", "history", "@rich", "--limit", "1")
        self.assertEqual((row["_"], row["id"], row["from_user"]["id"]), ("Message", 60, 55))
        self.start_server()
        self.assertEqual(self.traced("ipc", "me")["username"], "office")
        self.assertFalse(list(self.home.rglob("*.session*")))

    def test_local_receipt_needs_no_fork(self):
        self.configure()
        self.start_server()
        plan = self.invoke("--agent", "--account", "work", "send", "@example", "hello", "--dry-run")
        receipt = self.traced("local", "receipt", plan["data"]["plan_id"])
        self.assertEqual(receipt["status"], "pending")