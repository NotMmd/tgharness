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
