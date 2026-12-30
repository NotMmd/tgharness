"""Offline TL round trips for single-message review and readback."""
from unittest import IsolatedAsyncioTestCase

from .base import OfflineCase

ACC = ("--agent", "--account", "work")
EDIT = ("edit-message", "@example", "71", "سلام 🌱", "--topic", "7")
DELETE = ("delete-message", "-77", "71", "--scope", "self")


class MutationTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "90", "--per-chat", "8")
        self.writes = self.home / "writes"

    def approved(self, args):
        key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        return key

    def test_edit(self):
        plan = self.invoke("--direct", *ACC, *EDIT, "--dry-run")["data"]
        self.start_server()
        effect = plan["effect"]
        self.assertEqual((effect["before"], effect["after"]), ("سلام 👋", "سلام 🌱"))
        self.assertEqual(effect["change"], {"start": 5, "removed": 1, "inserted": 1})
        key = plan["plan_id"]
        self.invoke(*ACC, *EDIT, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())
        self.approve(key)
        data = self.invoke(*ACC, *EDIT, "--execute", key)["data"]
        self.assertEqual(data["status"], "verified")
        self.assertNotIn("سلام", str(data))
        self.invoke(*ACC, *EDIT, "--execute", key, code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["edit"])

    def test_stale_version_never_reopens(self):
        self.start_server()
        for args, flag in [(EDIT, "changed"), (DELETE, "edited"), (EDIT, "wrong-peer"), (DELETE, "gone")]:
            with self.subTest(flag=flag):
                key = self.approved(args)
                marker = self.home / flag
                marker.touch()
                self.invoke(*ACC, *args, "--execute", key, code=1)
                marker.unlink()
                self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
                self.invoke(*ACC, *args, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())

    def test_scope(self):
        self.start_server()
        self.invoke("--json", *ACC, *DELETE[:-2], "--dry-run", code=2)
        self.invoke(*ACC, "delete-message", "@example", "71", "--scope", "self", "--dry-run", code=1)
        key = self.approved(DELETE)
        self.invoke(*ACC, *DELETE[:-1], "everyone", "--execute", key, code=1)
        self.assertFalse(self.writes.exists())
        for target, scope in [("-77", "self"), ("73", "everyone"), ("@example", "everyone")]:
            args = ("delete-message", target, "72" if target == "73" else "71", "--scope", scope)
            key = self.approved(args)
            data = self.invoke(*ACC, *args, "--execute", key)["data"]
            self.assertEqual((data["status"], data["scope"]), ("verified", scope))
            self.assertEqual(data["remote_visibility"], "not_checked")
            (self.home / "deleted").unlink()
        self.assertEqual(self.writes.read_text().splitlines(), ["self", "everyone", "channel"])

    def test_uncertain_results_delete(self):
        self.check_uncertain_results(DELETE, ("zero-pts", "absent", "ignored"))

    def test_uncertain_results_edit(self):
        self.check_uncertain_results(EDIT, ("ignored", "timeout"))

    def check_uncertain_results(self, args, flags):
        # Each case needs a preview, execution and replay within the fixture's burst budget.
        self.start_server()
        for count, flag in enumerate(flags, 1):
            with self.subTest(flag=flag, op=args[0]):
                key = self.approved(args)
                marker = self.home / flag
                marker.touch()
                out = self.invoke(*ACC, *args, "--execute", key, code=1)
                self.assertIsNotNone(out["data"], out["error"])
                self.assertEqual(out["data"]["status"], "outcome_unknown" if flag == "timeout" else "submitted_unverified")
                self.invoke(*ACC, *args, "--execute", key, code=1)
                self.assertEqual(len(self.writes.read_text().splitlines()), count)
                marker.unlink()
                (self.home / "deleted").unlink(missing_ok=True)

    def test_refuse_unsafe(self):
        self.start_server()
        for args in [(*EDIT[:3], "سلام 👋"), (*EDIT[:3], "  "), (*EDIT[:2], "0", "new"),
                     (*EDIT[:2], "2147483648", "new"), (*EDIT[:-1], "9")]:
            self.invoke(*ACC, *args, "--dry-run", code=1)
        for flag in ("formatted", "not-mine"):
            (self.home / flag).touch()
            self.invoke(*ACC, *EDIT, "--dry-run", code=1)
            self.invoke(*ACC, *DELETE[:-1], "everyone", "--dry-run", code=1)
            (self.home / flag).unlink()
        self.assertFalse(self.writes.exists())

    def test_competing_plans(self):
        import json
        import subprocess
        from concurrent.futures import ThreadPoolExecutor
        self.start_server()
        requests = [(args, self.approved(args)) for args in (EDIT, (*EDIT[:3], "second edit"))]

        def go(row):
            args, key = row
            p = subprocess.run([*self.cli, *ACC, *args, "--execute", key], timeout=20, **self.options)
            self.assertFalse(p.stderr)
            result = json.loads(p.stdout)
            return result["data"]["status"] if result["ok"] else result["error"]["code"]

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(go, requests), ["verified", "SCOPE_CHANGED"])
        self.assertEqual(self.writes.read_text().splitlines(), ["edit"])


class LegacyDelete(IsolatedAsyncioTestCase):
    async def test_no_scope_escalation(self):
        from unittest.mock import AsyncMock
        from pyrogram import raw
        from tgharness.core.gateway import dispatch_convenience
        from tgharness.core.errors import HarnessError
        app = AsyncMock()
        app.resolve_peer.return_value = raw.types.InputPeerChannel(channel_id=1234567890, access_hash=1)
        args = dict(chat_id="@example", message_ids=[71], revoke=False)
        with self.assertRaises(HarnessError):
            await dispatch_convenience(app, "delete", args)
        app.delete_messages.assert_not_awaited()
