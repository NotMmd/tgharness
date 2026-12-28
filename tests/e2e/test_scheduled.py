"""Native scheduled queue only, with a real CLI and a synthetic Telegram boundary."""
from datetime import datetime, timedelta, timezone

from .base import OfflineCase

ACC = ("--agent", "--account", "work")


def future(days=1):
    return (datetime.now(timezone(timedelta(hours=3, minutes=30))) + timedelta(days=days)).replace(microsecond=0).isoformat()


class Scheduled(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.writes = self.home / "writes"
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "120", "--per-chat", "8")

    def test_preview(self):
        at = future()
        args = ("schedule", "73", "سلام 🌱", "--at", at, "--dry-run")
        effect = self.invoke("--direct", *ACC, *args)["data"]["effect"]
        self.assertEqual(effect["at"], at)
        self.assertEqual(effect["scheduled_at"], int(datetime.fromisoformat(at).timestamp()))
        self.assertEqual(effect["text"], "سلام 🌱")
        self.start_server()
        self.assertEqual(self.invoke(*ACC, *args)["data"]["effect"], effect)
        for bad in (at[:19], at[:19] + "-00:00", at[:19] + "+24:00", at[:19] + "+01:60",
                    at[:19] + ".1Z", "2020-01-01T00:00:00Z", future(0), future(366), "online"):
            response = self.invoke(*ACC, "schedule", "73", "x", "--at", bad, "--dry-run", code=1)
            self.assertEqual(response["error"]["code"], "INVALID_SCHEDULE")
        self.assertFalse(self.writes.exists())

    def reviewed(self, *args, code=0):
        key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        return self.invoke(*ACC, *args, "--execute", key, code=code)["data"]

    def test_create(self):
        self.start_server()
        at = future()
        text = "سلام 🌱 **plain**"
        data = self.reviewed("schedule", "@example", text, "--topic", "7", "--at", at, "--silent")
        self.assertEqual((data["status"], data["verification"], data["scheduled_id"]), ("verified", "scheduled", 101))
        self.assertEqual(data["scheduled_at"], int(datetime.fromisoformat(at).timestamp()))
        self.assertEqual(data["delivery"], "unconfirmed")
        self.assertNotIn("message_id", data)
        self.assertNotIn("plain", str(self.invoke("receipt", data["plan_id"])))
        page = self.invoke(*ACC, "--view", "brief", "history", "-1001234567890", "--scheduled")
        self.assertEqual(page["meta"]["id_kind"], "scheduled_id")
        self.assertEqual(page["data"][0]["text"], text)
        self.assertEqual(int(page["data"][0]["id"]), data["scheduled_id"])
        self.assertEqual(self.writes.read_text().splitlines(), ["schedule"])

    def test_move_then_cancel(self):
        self.start_server()
        queued = self.reviewed("schedule", "73", "private text", "--at", future(), "--silent")
        mid = str(queued["scheduled_id"])
        at = future(2)
        move = self.reviewed("reschedule", "73", mid, "--at", at)
        self.assertEqual(move["verification"], "rescheduled")
        self.assertEqual(move["previous_at"], queued["scheduled_at"])
        self.assertEqual(move["scheduled_at"], int(datetime.fromisoformat(at).timestamp()))
        self.assertEqual(move["delivery"], "unconfirmed")
        self.assertNotIn("private text", str(move))
        cancel = self.reviewed("cancel-scheduled", "73", mid)
        self.assertEqual(cancel["verification"], "cancelled")
        self.assertEqual(cancel["previous_at"], move["scheduled_at"])
        self.assertNotIn("message_id", cancel)
        self.assertNotIn("private text", str(cancel))
        self.assertEqual(self.invoke(*ACC, "history", "73", "--scheduled")["data"], [])
        self.assertEqual(self.writes.read_text().splitlines(), ["schedule", "reschedule", "cancel"])

    def test_modified_after_approval(self):
        self.start_server()
        for marker in ("queue-edited", "queue-moved", "queue-raced"):
            args = ("cancel-scheduled", "73", "99")
            key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            flag = self.home / marker
            flag.touch()
            failure = self.invoke(*ACC, *args, "--execute", key, code=1)
            self.assertEqual(failure["error"]["code"], "SCHEDULE_CHANGED" if marker == "queue-raced" else "SCOPE_CHANGED")
            flag.unlink()
            self.invoke(*ACC, *args, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())

    def test_unsafe_targets(self):
        self.start_server()
        for marker in ("queue-missing", "queue-wrong-peer", "queue-other", "queue-repeat", "queue-soon"):
            flag = self.home / marker
            flag.touch()
            self.invoke(*ACC, "cancel-scheduled", "73", "99", "--dry-run", code=1)
            flag.unlink()
        for args in (("cancel-scheduled", "73", "0"), ("cancel-scheduled", "@example", "99"),
                     ("schedule", "73", "x", "--topic", "7", "--at", future())):
            self.invoke(*ACC, *args, "--dry-run", code=1)
        self.assertFalse(self.writes.exists())

    def test_uncertain_write(self):
        self.start_server()
        for marker, status in (("queue-timeout", "outcome_unknown"), ("no-queued-update", "outcome_unknown"),
                               ("queue-mismatch", "submitted_unverified")):
            flag = self.home / marker
            flag.touch()
            args = ("schedule", "73", "private text", "--at", future())
            data = self.reviewed(*args, code=1)
            flag.unlink()
            self.assertEqual(data["status"], status)
            self.assertEqual(data["delivery"], "unconfirmed")
            self.assertNotIn("private text", str(data))
            self.invoke(*ACC, *args, "--execute", data["plan_id"], code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["schedule"] * 3)

    def test_cancel_requires_positive_evidence(self):
        self.start_server()
        for marker in ("queue-retained", "queue-delivered", "queue-no-ack"):
            mid = self.reviewed("schedule", "73", "cancel me", "--at", future())["scheduled_id"]
            flag = self.home / marker
            flag.touch()
            data = self.reviewed("cancel-scheduled", "73", str(mid), code=1)
            flag.unlink()
            self.assertNotEqual(data["status"], "verified")
            self.assertNotIn("verification", data)
        self.assertEqual(self.writes.read_text().splitlines(), ["schedule", "cancel"] * 3)

    def test_quoted_topic_not_plain(self):
        (self.home / "queue-quote").touch()
        self.invoke(*ACC, "cancel-scheduled", "@example", "99", "--topic", "7", "--dry-run", code=1)
        self.assertFalse(self.writes.exists())

    def test_last_second_check(self):
        import asyncio
        from unittest.mock import AsyncMock, patch
        from tgharness.operations import scheduled
        from tgharness.core.errors import HarnessError
        app = AsyncMock()
        with patch.object(scheduled, "time") as clock:
            now = int(datetime.now(timezone.utc).timestamp())
            at = datetime.fromtimestamp(now + 65, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            clock.time.return_value = now
            effect = dict(operation="schedule", scheduled_at=scheduled.parse_time(at))
            clock.time.return_value = now + 70
            data = {}
            with self.assertRaises(HarnessError):
                asyncio.run(scheduled.execute(app, effect, object(), data))
            self.assertEqual(data["status"], "not_applied")
            app.invoke.assert_not_awaited()

    def test_changed_time_cannot_reuse_plan(self):
        self.start_server()
        args = ("schedule", "73", "private", "--at")
        at = future()
        key = self.invoke(*ACC, *args, at, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        self.invoke(*ACC, *args, future(2), "--execute", key, code=1)
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
        self.invoke(*ACC, *args, at, "--execute", key, code=1)
        self.assertFalse(self.writes.exists())
