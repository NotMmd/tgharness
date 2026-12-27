from .base import OfflineCase


class Inbox(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.calls = self.home / "inbox-calls"

    def inbox(self, *flags, code=0):
        return self.invoke("--agent", "--json", "--account", "work", "inbox", *flags, code=code)

    def test_one_message_two_proofs_and_distinct_chats(self):
        first = self.inbox("--limit", "1")
        self.assertEqual(first["meta"]["transport"], "direct")
        row, = first["data"]
        self.assertEqual(row["chat"], {"id": "-7", "name": "team"})
        self.assertEqual(row["unread"], 2)
        self.assertEqual(row["latest"]["text"], "latest")
        self.assertEqual(row["latest"]["sender"]["name"], "مینا")
        self.assertIn("date", row["latest"])
        msg, = row["earlier"]
        self.assertEqual(msg["reasons"], {"mention": "entity.username", "reply": "parent.from_id"})
        self.assertEqual(msg["ref"], "m1:202:-7:41")
        self.assertEqual(msg["text"], "👋 @OFFICE سلام")
        self.assertEqual(row["reasons"]["unread"], "dialog.unread_count")
        self.assertEqual(row["reasons"]["mentions"], "dialog.unread_mentions_count")
        self.assertEqual(first["meta"]["rpc_used"], 3)
        self.assertEqual(self.calls.read_text().splitlines(), ["dialogs 0 30", "history -7 12"])
        self.start_server()
        rest = self.inbox("--cursor", first["meta"]["next_cursor"])
        self.assertEqual(rest["meta"]["transport"], "ipc")
        self.assertEqual([r["chat"]["id"] for r in rest["data"]], ["11", "12"])
        self.assertEqual(rest["data"][0]["latest"]["id"], "41")
        self.assertEqual(rest["data"][0]["latest"]["sender"]["id"], "11")
        self.assertEqual(rest["data"][1]["reasons"], {"marked": "dialog.unread_mark"})
        self.assertFalse(rest["meta"]["has_more"])
        self.assertFalse((self.home / "writes").exists())

    def test_budget_admission_and_unchecked_evidence(self):
        from tgharness.core import limits
        self.start_server()
        session = self.home / "sessions" / "office.session"
        before = limits.status(session)["remaining"]["read"]
        short = self.inbox("--rpc-limit", "2")
        self.assertEqual(before - limits.status(session)["remaining"]["read"], 2)
        self.assertEqual(short["meta"]["rpc_used"], 2)
        self.assertTrue(short["meta"]["partial"])
        self.assertIsNone(short["meta"]["has_more"])
        self.assertIn("rpc_limit", short["data"][0]["gaps"])
        self.assertNotIn("earlier", short["data"][0])
        self.assertEqual(self.calls.read_text(), "dialogs 0 30\n")
        capped = self.inbox("--scan-limit", "1")
        self.assertEqual([r["chat"]["id"] for r in capped["data"]], ["11"])
        self.assertTrue(capped["meta"]["partial"])
        self.inbox("--folder", "all", "--scan-limit", "5", "--rpc-limit", "3")
        self.assertEqual(self.calls.read_text().splitlines()[-2:], ["dialogs 0 3", "dialogs 1 2"])

    def test_invalid_budget_no_reads(self):
        self.start_server()
        for flags in [("--scan-limit", "101"), ("--rpc-limit", "9"), ("--folder", "all", "--rpc-limit", "2")]:
            self.assertEqual(self.inbox(*flags, code=1)["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse(self.calls.exists())

    def test_history_access_loss_is_partial_but_flood_is_global(self):
        self.start_server()
        (self.home / "history-denied").touch()
        result = self.inbox()
        self.assertTrue(result["meta"]["partial"])
        self.assertIn("history_unavailable", result["data"][0]["gaps"])
        self.assertEqual(result["data"][1]["chat"]["id"], "11")
        (self.home / "history-denied").unlink()
        (self.home / "history-flood").touch()
        result = self.inbox(code=1)
        self.assertEqual(result["error"]["code"], "FLOOD_PREMIUM_WAIT")
        self.assertEqual(result["error"]["retry_after"], 45)

    def test_parent_requires_same_peer_and_telegram_flag_is_not_a_mention(self):
        self.start_server()
        (self.home / "foreign-parent").touch()
        missing = self.inbox()
        row = missing["data"][0]
        self.assertNotIn("PRIVATE_PARENT", str(missing))
        self.assertEqual(row["earlier"][0]["reasons"], {"mention": "entity.username"})
        self.assertIn("parent_unchecked", row["gaps"])
        (self.home / "foreign-parent").unlink()
        (self.home / "external-reply").touch()
        other = self.inbox()["data"][0]["earlier"][0]
        self.assertEqual(other["reasons"], {"attention": "message.mentioned"})

    def test_forum_routing_header_does_not_prove_a_reply(self):
        (self.home / "channel").touch()
        result = self.inbox("--folder", "archive")
        row, = result["data"]
        self.assertEqual(row["folder"], "archive")
        self.assertEqual(row["latest"]["reasons"], {"mention": "entity.user_id"})
        self.assertEqual(row["latest"]["ref"], "m1:202:-1001234567890:41:7")
        self.assertFalse(result["meta"]["partial"])

    def test_cursor_rejects_different_identity_or_budget(self):
        self.start_server()
        cursor = self.inbox("--limit", "1")["meta"]["next_cursor"]
        self.assertEqual(self.inbox("--cursor", cursor, "--scan-limit", "10", code=1)["error"]["code"], "INVALID_CURSOR")
        (self.home / "switched").touch()
        self.assertEqual(self.inbox("--cursor", cursor, code=1)["error"]["code"], "INVALID_CURSOR")

    def test_busy_inbox_caps_scanning_before_ranking_and_history(self):
        (self.home / "busy").touch()
        result = self.inbox("--limit", "30")
        meta = result["meta"]
        self.assertEqual(meta["rpc_used"], 5)
        self.assertEqual(meta["collected"], 30)
        self.assertEqual(self.calls.read_text().splitlines(), ["dialogs 0 30", "history -30 12",
                                                             "history -29 12", "history -28 12"])
        self.assertEqual([r["chat"]["id"] for r in result["data"]], [str(-i) for i in range(30, 0, -1)])
        self.assertEqual(sum("rpc_limit" in row.get("gaps", []) for row in result["data"]), 27)
        self.assertTrue(meta["partial"])
        self.assertTrue(meta["scan_incomplete"])
        self.assertIsNone(meta["next_cursor"])
