from .base import OfflineCase
from tgharness.core import limits

CHAT = "-1001234567890"


class Changes(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        limits.configure(self.home / "sessions" / "office.session", {"burst": 12, "read": 90})
        self.root = self.home / "sessions" / ".tgharness-checkpoints"

    def page(self, *flags, consumer="cron", chat=CHAT, code=0):
        return self.invoke("--agent", "--json", "--account", "work", "changes", chat,
                           "--consumer", consumer, *flags, code=code)

    def test_backfill_retries_before_staging(self):
        (self.home / "short-history").touch()
        gap = self.home / "missing-tail"
        gap.touch()
        flags = ("--since-last", "--backfill", "7")
        failed = self.page(*flags, chat="202", code=1)
        self.assertEqual(failed["error"]["code"], "HISTORY_GAP")
        gap.unlink()
        self.start_server()
        retry = self.page(*flags, chat="202")
        self.assertFalse(retry["meta"]["replayed"])
        self.assertEqual([int(row["id"]) for row in retry["data"]], list(range(18, 25)))
        self.assertEqual(self.page("--ack", retry["meta"]["ack"], chat="202")["meta"]["committed"], "24")

    def test_portable_cursor_freezes_snapshot_across_restart(self):
        first = self.page("--backfill", "5", "--limit", "2")
        self.assertEqual([r["id"] for r in first["data"]], ["45", "46"])
        self.assertTrue(first["meta"]["has_more"])
        self.assertNotIn("ack", first["meta"])
        (self.home / "new-arrivals").touch()
        self.start_server()
        second = self.page("--cursor", first["meta"]["next_cursor"])
        self.assertEqual([r["id"] for r in second["data"]], ["47", "48", "49"])
        self.assertFalse(second["meta"]["has_more"])
        newer = self.page("--cursor", second["meta"]["next_cursor"])
        self.assertEqual([r["id"] for r in newer["data"]], ["50", "51"])
        self.assertFalse(self.root.exists())

    def test_crash_before_ack_replays_same_refs_then_only_new(self):
        flags = ("--since-last",)
        first = self.page(*flags, "--backfill", "4", "--limit", "2")
        pending = first["meta"]["ack"]
        self.assertIsNone(first["meta"]["committed"])
        (self.home / "new-arrivals").touch()
        self.start_server()
        replay = self.page(*flags)
        self.assertEqual(replay["data"], first["data"])
        self.assertEqual(replay["meta"]["ack"], pending)
        self.assertTrue(replay["meta"]["replayed"])
        self.assertEqual(self.page("--ack", pending)["meta"]["committed"], "47")
        next_page = self.page(*flags)
        self.assertEqual([r["id"] for r in next_page["data"]], ["48", "49"])
        self.assertEqual(self.page("--ack", pending)["meta"]["committed"], "47")
        self.page("--ack", next_page["meta"]["ack"])
        more = self.page(*flags)
        self.assertEqual([r["id"] for r in more["data"]], ["50", "51"])
        self.page("--ack", more["meta"]["ack"])
        empty = self.page(*flags)
        self.assertEqual(empty["data"], [])
        self.assertNotIn("ack", empty["meta"])
        self.assertEqual(empty["meta"]["committed"], "51")
        self.assertNotIn("PRIVATE_FIXTURE", (self.root / "streams.json").read_text())

    def test_now_and_isolation(self):
        self.start_server()
        flags = ("--since-last",)
        self.assertEqual(self.page(*flags, code=1)["error"]["code"], "START_REQUIRED")
        a = self.page(*flags, "--from-now")
        self.assertEqual(a["data"], [])
        b = self.page(*flags, "--backfill", "1", consumer="other")
        self.assertEqual(b["data"][0]["id"], "49")
        key = a["meta"]["ack"]
        for opts, who in [((), "other"), (("--topic", "7"), "cron"), (("--kind", "media"), "cron")]:
            self.assertEqual(self.page("--ack", key, *opts, consumer=who, code=1)["error"]["code"], "STALE_ACK")
        (self.home / "switched").touch()
        self.assertEqual(self.page("--ack", key, code=1)["error"]["code"], "STALE_ACK")
        (self.home / "switched").unlink()
        self.page("--ack", key)
        (self.home / "new-arrivals").touch()
        self.assertEqual(self.page(*flags)["data"][0]["id"], "50")
        self.assertEqual(self.page(*flags, consumer="other")["meta"]["ack"], b["meta"]["ack"])

    def test_denied_or_changed_page_never_commits(self):
        self.start_server()
        first = self.page("--since-last", "--backfill", "11")
        ledger = self.root / "streams.json"
        before = ledger.read_bytes()
        (self.home / "deny-history").touch()
        for flags in [("--since-last",), ("--ack", first["meta"]["ack"])]:
            self.assertEqual(self.page(*flags, code=1)["error"]["type"], "ChannelPrivate")
        (self.home / "deny-history").unlink()
        (self.home / "context-gap").touch()  # lost #40, not the end of the page
        self.assertEqual(self.page("--since-last", code=1)["error"]["code"], "PAGE_CHANGED")
        self.assertEqual(ledger.read_bytes(), before)
        state = self.page("--status")["meta"]
        self.assertTrue(state["pending"])
        self.assertEqual(state["streams"], 1)
        self.assertNotIn("ack", state)
        self.assertTrue(self.page("--forget", state["version"])["meta"]["forgotten"])
        self.assertEqual(self.page("--status")["meta"]["streams"], 0)

    def test_filters_bytes_and_portable_cursor_scope(self):
        self.start_server()
        err = self.page("--since-last", "--backfill", "2", "--max-bytes", "2", code=1)
        self.assertEqual(err["error"]["code"], "ITEM_TOO_LARGE")
        self.assertFalse(self.root.exists())
        first = self.page("--backfill", "3", "--topic", "7", "--kind", "media", "--max-bytes", "300")
        self.assertEqual(len(first["data"]), 1)
        self.assertIn("می‌رسیم", first["data"][0]["caption"])
        cursor = first["meta"]["next_cursor"]
        for flags in [("--topic", "7"), ("--kind", "media")]:
            self.assertEqual(self.page("--cursor", cursor, *flags, code=1)["error"]["code"], "INVALID_CURSOR")
        last = self.page("--cursor", cursor, "--topic", "7", "--kind", "media")
        self.assertEqual([r["id"] for r in last["data"]], ["48", "49"])
        empty = self.page("--since-last", "--backfill", "2", "--topic", "8")
        self.assertEqual(empty["data"], [])
        self.assertEqual(empty["meta"]["scanned"], 2)
        self.assertEqual(self.page("--ack", empty["meta"]["ack"], "--topic", "8")["meta"]["committed"], "49")

    def test_read_recovery_outside_coverage(self):
        (self.home / "review-window").touch()
        flags = ("--recheck", "2")
        first = self.page(*flags, "--since-last", "--backfill", "3")
        old = next(row for row in first["data"] if row["id"] == "47")
        self.page(*flags, "--ack", first["meta"]["ack"])
        self.start_server()
        (self.home / "edited").touch()
        quiet = self.page(*flags, "--since-last")
        self.assertEqual(quiet["data"], [])
        self.assertEqual(quiet["meta"]["updates"], [])
        self.assertNotIn(old["id"], quiet["meta"]["coverage"]["checked"])
        fresh = self.invoke("--agent", "--account", "work", "inspect", old["ref"])
        self.assertEqual(fresh["meta"]["transport"], "ipc")
        self.assertNotEqual(old.get("caption"), fresh["data"]["caption"])
        self.assertEqual(fresh["data"]["caption"], "PRIVATE_EDIT")
        guide = self.invoke("--agent", "schema", "changes")["data"]["description"]
        for term in ("coverage.checked", "inspect", "history"):
            self.assertIn(term, guide)

    def test_recheck_edits_without_new_messages_and_replay(self):
        (self.home / "review-window").touch()
        flags = ("--recheck", "3")
        first = self.page(*flags, "--since-last", "--from-now")
        self.assertEqual(first["data"], [])
        self.assertEqual(first["meta"]["coverage"]["tracking"], ["47", "48", "49"])
        self.assertEqual(first["meta"]["updates"], [])
        self.page(*flags, "--ack", first["meta"]["ack"])
        self.start_server()
        (self.home / "edited").touch()
        diff = self.page(*flags, "--since-last")
        self.assertEqual(diff["data"], [])
        self.assertEqual(diff["meta"]["through"], "49")
        update, = diff["meta"]["updates"]
        self.assertEqual(update["type"], "edited")
        self.assertEqual(update["ref"], "m1:202:-1001234567890:47:7")
        import json
        text = str(json.loads((self.root / "streams.json").read_text()))
        for secret in ("PRIVATE_EDIT", "FILE_FIXTURE", "می‌رسیم", "mina_test", "file-47.pdf"):
            self.assertNotIn(secret, text)
        retry = self.page(*flags, "--since-last")
        self.assertEqual(retry["meta"]["updates"], [update])
        key = diff["meta"]["ack"]
        self.assertEqual(retry["meta"]["ack"], key)
        self.assertEqual(self.page("--ack", key, code=1)["error"]["code"], "STALE_ACK")
        self.page(*flags, "--ack", key)
        quiet = self.page(*flags, "--since-last")
        self.assertEqual(quiet["meta"]["updates"], [])
        self.assertNotIn("ack", quiet["meta"])

    def test_recheck_reply_and_reaction_evidence_is_bounded(self):
        (self.home / "review-window").touch()
        self.start_server()
        flags = ("--recheck", "2")
        first = self.page(*flags, "--since-last", "--backfill", "5")
        self.assertEqual(len(first["data"]), 5)
        self.page(*flags, "--ack", first["meta"]["ack"])
        for name in ("replied", "reacted", "new-arrivals", "edited"):
            (self.home / name).touch()
        result = self.page(*flags, "--since-last")
        self.assertEqual([m["id"] for m in result["data"]], ["50", "51"])
        meta = result["meta"]
        self.assertEqual(meta["coverage"]["checked"], ["48", "49"])
        self.assertEqual(meta["coverage"]["tracking"], ["50", "51"])
        self.assertEqual((self.home / "review-reads").read_text(), "48 49\n")
        self.assertFalse(meta["partial"])
        counts, reactions, reply = meta["updates"]
        self.assertEqual((counts["type"], counts["before"], counts["after"]), ("replies_changed", 1, 3))
        self.assertEqual((reactions["type"], reactions["before"], reactions["after"]), ("reactions_changed", 2, 2))
        self.assertEqual(reply, dict(type="reply", ref=first["data"][-1]["ref"], reply_ref=result["data"][0]["ref"]))
        self.page(*flags, "--ack", meta["ack"])
        self.assertEqual(self.page(*flags, "--since-last")["meta"]["updates"], [])

    def test_recheck_missing_is_not_deleted_and_can_recover(self):
        self.start_server()
        (self.home / "review-window").touch()
        flags = ("--recheck", "3")
        first = self.page(*flags, "--since-last", "--from-now")
        self.page(*flags, "--ack", first["meta"]["ack"])
        ledger = self.root / "streams.json"
        before = ledger.read_bytes()
        for marker, error in [("deny-review", "ChannelPrivate"), ("review-other", "HarnessError")]:
            (self.home / marker).touch()
            self.assertEqual(self.page(*flags, "--since-last", code=1)["error"]["type"], error)
            self.assertEqual(ledger.read_bytes(), before)
            (self.home / marker).unlink()
        (self.home / "review-gap").touch()
        gap = self.page(*flags, "--since-last")["meta"]
        self.assertTrue(gap["partial"])
        self.assertEqual(gap["coverage"]["unavailable"], ["47", "49"])
        self.assertEqual([u["type"] for u in gap["updates"]], ["unavailable", "unavailable"])
        self.assertNotIn("deleted", str(gap))
        self.page(*flags, "--ack", gap["ack"])
        still = self.page(*flags, "--since-last")["meta"]
        self.assertTrue(still["partial"])
        self.assertEqual(still["updates"], [])
        self.assertNotIn("ack", still)
        (self.home / "review-gap").unlink()
        (self.home / "edited").touch()
        recovered = self.page(*flags, "--since-last")["meta"]
        self.assertEqual(recovered["coverage"]["gap"], ["47", "49"])
        self.assertEqual([u["type"] for u in recovered["updates"]], ["available", "edited", "available"])

    def test_interrupted_lookup_reports_gap_without_advancing(self):
        self.start_server()
        (self.home / "review-window").touch()
        flags = ("--recheck", "2")
        first = self.page(*flags, "--since-last", "--from-now")
        self.page(*flags, "--ack", first["meta"]["ack"])
        ledger = self.root / "streams.json"
        before = ledger.read_bytes()
        (self.home / "new-arrivals").touch()
        (self.home / "interrupt-review").touch()
        failure = self.page(*flags, "--since-last", code=1)
        self.assertEqual(failure["error"]["code"], "RECHECK_GAP")
        self.assertEqual(failure["error"]["gap"], ["48", "49"])
        self.assertNotIn("private error", str(failure))
        self.assertEqual(ledger.read_bytes(), before)
        (self.home / "interrupt-review").unlink()
        again = self.page(*flags, "--since-last")
        self.assertEqual([row["id"] for row in again["data"]], ["50", "51"])
