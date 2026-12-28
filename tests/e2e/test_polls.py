"""Native Telegram polls in the isolated command/IPC fixture."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
CLOSE = ("close-poll", "@example", "85")
SEND = ("send-poll", "@example", "کی؟", "صبح", "شب", "--multiple-choice", "--open-period", "60", "--topic", "7")
RESULTS = ("poll-results", "@example", "85")


class Polls(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.writes = self.home / "writes"
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "120", "--per-chat", "8")

    def test_aggregate(self):
        row = self.invoke("--direct", *ACC, *RESULTS)["data"]
        self.assertEqual(row["poll_id"], "9007199254740993")
        self.assertEqual(row["total_voters"], 3)
        self.assertTrue(row["anonymous"] and row["multiple_choice"])
        self.assertEqual(row["options"], [{"text": "صبح", "votes": 3}, {"text": "شب", "votes": 1}])
        self.assertNotIn("70707070", str(row))
        (self.home / "real-zero").touch()
        zero = self.invoke(*ACC, *RESULTS)["data"]
        self.assertEqual(zero["counts"], "complete")
        self.assertEqual(zero["options"][1]["votes"], 0)
        self.assertFalse(self.writes.exists())

    def test_incomplete_and_hidden(self):
        self.start_server()
        for flag in ("partial", "hidden", "duplicate", "minimal"):
            marker = self.home / flag
            marker.touch()
            row = self.invoke(*ACC, *RESULTS)["data"]
            self.assertEqual(row["counts"], "hidden" if flag == "hidden" else "incomplete")
            self.assertEqual([opt["votes"] for opt in row["options"]], [None, 1] if flag == "partial" else [None, None])
            if flag == "hidden":
                self.assertIsNone(row["total_voters"])
            self.assertNotIn("70707070", str(row))
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def test_send(self):
        plan = self.invoke(*ACC, *SEND, "--dry-run")["data"]
        self.assertEqual(plan["effect"]["poll"], dict(question="کی؟", options=["صبح", "شب"], anonymous=True,
                                                     multiple_choice=True, open_period=60))
        self.assertFalse(self.writes.exists())
        self.start_server()
        key = plan["plan_id"]
        self.approve(key)
        data = self.invoke(*ACC, *SEND, "--execute", key)["data"]
        self.assertEqual((data["status"], data["message_id"], data["poll_id"]), ("verified", "86", "9007199254740993"))
        self.assertNotIn("صبح", str(data))
        self.invoke(*ACC, *SEND, "--execute", key, code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["send-poll"])

    def test_close(self):
        self.start_server()
        preview = self.invoke(*ACC, *CLOSE, "--dry-run")["data"]
        self.assertEqual(preview["effect"]["poll_id"], "9007199254740993")
        self.assertEqual(preview["effect"]["close_date"], 160)
        self.assertNotIn("70707070", str(preview))
        self.assertFalse(self.writes.exists())
        key = preview["plan_id"]
        self.approve(key)
        (self.home / "partial").touch()  # Vote changes must not change the approved definition.
        data = self.invoke(*ACC, *CLOSE, "--execute", key)["data"]
        self.assertEqual(data["verification"], "poll_closed")
        self.assertTrue(self.invoke(*ACC, *RESULTS)["data"]["closed"])
        self.assertEqual(self.invoke(*ACC, *CLOSE, "--dry-run", code=1)["error"]["code"], "POLL_CLOSED")
        self.assertEqual(self.writes.read_text().splitlines(), ["close-poll"])

    def test_send_binding(self):
        self.start_server()
        for change in ((*SEND, "--public-voters"), (*SEND[:3], "شب", "صبح", *SEND[5:]),
                       (*SEND[:5], *SEND[6:]), (*SEND[:7], "61", *SEND[8:])):
            key = self.invoke(*ACC, *SEND, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            err = self.invoke(*ACC, *change, "--execute", key, code=1)
            self.assertEqual(err["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse(self.writes.exists())

    def test_close_binding(self):
        # Run close and send in separate sessions: together they need 18 admissions.
        self.start_server()
        for flag in ("not-creator", "new-id", "reordered", "wrong-poll-chat", "different-date"):
            key = self.invoke(*ACC, *CLOSE, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            result = self.invoke(*ACC, *CLOSE, "--execute", key, code=1)
            expected = {"not-creator": "NOT_AUTHOR", "wrong-poll-chat": "TARGET_MISMATCH"}
            self.assertEqual(result["error"]["code"], expected.get(flag, "SCOPE_CHANGED"), flag)
            self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def test_denials(self):
        self.start_server()
        for args in (SEND[:4], (*SEND[:4], "صبح"), (*SEND[:5], "--open-period", "4"),
                     (*SEND[:5], "--open-period", "2628001"), (*SEND[:3], "  ", "ok")):
            self.assertEqual(self.invoke(*ACC, *args, "--dry-run", code=1)["error"]["code"], "INVALID_ARGUMENT")
        (self.home / "no-polls").touch()
        self.assertEqual(self.invoke(*ACC, *SEND, "--dry-run", code=1)["error"]["code"], "ACCESS_DENIED")
        self.assertEqual(self.invoke(*ACC, *CLOSE, "--topic", "7", "--dry-run", code=1)["error"]["code"], "TOPIC_MISMATCH")
        self.assertEqual(self.invoke(*ACC, "poll-results", "@example", "71", code=1)["error"]["code"], "NOT_POLL")
        self.assertFalse(self.writes.exists())

    def test_send_no_retry(self):
        self._no_retry(SEND, (("missing-id", "outcome_unknown"), ("reordered", "submitted_unverified"),
                              ("hidden", "submitted_unverified")))
        self.assertEqual(self.writes.read_text().splitlines(), ["send-poll"] * 3)

    def test_close_no_retry(self):
        self._no_retry(CLOSE, (("still-open", "submitted_unverified"), ("close-timeout", "outcome_unknown")))
        self.assertEqual(self.writes.read_text().splitlines(), ["close-poll"] * 2)

    def _no_retry(self, args, cases):
        self.start_server()
        for flag, status in cases:
            key = self.invoke(*ACC, *args, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            out = self.invoke(*ACC, *args, "--execute", key, code=1)
            self.assertEqual(out["data"]["status"], status)
            self.assertFalse(out["error"]["retryable"])
            if args == CLOSE:
                self.assertEqual(out["data"]["message_id"], "85")
            marker.unlink()
            replay = self.invoke(*ACC, *args, "--execute", key, code=1)
            self.assertEqual(replay["error"]["code"], "ALREADY_CLAIMED", flag)
