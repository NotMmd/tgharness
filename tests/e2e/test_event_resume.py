"""Consumer offsets over fresh CLI processes and an isolated event daemon."""
import json
import select
import signal
import subprocess

from .base import OfflineCase, TIMEOUT
from .test_watch import ACC, CHAT


class Resume(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        (self.home / "emit").touch()
        self.server = self.start_server(events="work")
        self.invoke(*ACC, "limits-set", "--burst", "12")

    def read(self, *args, name="worker", code=0):
        return self.invoke(*ACC, "watch", "--chat", CHAT, "--consumer", name, "--timeout", "2",
                           "--limit", "1", *args, code=code)

    def test_replay_and_timeout(self):
        first = self.read()
        self.assertEqual(first["data"]["message"]["id"], "44")
        self.assertFalse(first["meta"]["replayed"])
        (self.home / "emit").unlink()
        cursor = first["meta"]["next_cursor"]
        second = self.read("--cursor", cursor, "--new")
        self.assertEqual(second["data"]["message"]["text"], "second\nline")
        self.assertTrue(second["meta"]["replayed"])
        self.assertNotEqual(first["data"]["event_id"], second["data"]["event_id"])
        again = self.read("--cursor", cursor)
        self.assertEqual(again["data"], second["data"])
        offset = again["meta"]["next_cursor"]
        self.assertEqual(offset, second["meta"]["next_cursor"])
        timeout = self.read("--cursor", offset)
        self.assertEqual(timeout["data"]["status"], "timeout")
        self.assertEqual(timeout["meta"]["next_cursor"], offset)
        for name, flags in (("other", []), ("worker", ["--files"])):
            bad = self.read("--cursor", cursor, *flags, name=name, code=1)
            self.assertEqual(bad["error"]["code"], "INVALID_CURSOR")

    def test_restart_reports_gap_and_offers_stateless_changes(self):
        cursor = self.read()["meta"]["next_cursor"]
        self.server.send_signal(signal.SIGINT)
        self.server.wait(timeout=TIMEOUT)
        (self.home / "emit").unlink()
        self.start_server(events="work")
        gap = self.read("--cursor", cursor, code=1)
        self.assertEqual(gap["error"]["code"], "EVENT_GAP")
        self.assertTrue(gap["meta"]["partial"])
        hint = gap["meta"]["recovery"]
        self.assertEqual(hint, {"op": "changes", "args": {"chat_id": CHAT, "consumer": "worker",
                                                       "backfill": 20, "limit": 20}})
        opts = hint["args"]
        self.invoke(*ACC, hint["op"], opts["chat_id"], "--consumer", opts["consumer"],
                    "--backfill", str(opts["backfill"]), "--limit", str(opts["limit"]))

    def test_event_received_while_cli_is_gone(self):
        # Reattach a different handler group while the named reader is offline.
        (self.home / "watch-events").touch()
        cmd = [*self.cli, *ACC, "watch", "--chat", CHAT, "--mentions", "--consumer", "worker"]
        with subprocess.Popen(cmd, **self.options) as child:
            try:
                self.assertTrue(select.select([child.stdout], [], [], TIMEOUT)[0])
                row = json.loads(child.stdout.readline())
                self.assertTrue(row["meta"]["more"])
                self.assertEqual(row["data"]["message"]["id"], "14")
                child.send_signal(signal.SIGINT)
                child.wait(timeout=TIMEOUT)
                self.assertEqual(child.returncode, 130)
            finally:
                if child.poll() is None:
                    child.kill()
        prior = self.read("--mentions", "--cursor", row["meta"]["next_cursor"])
        self.assertEqual(prior["data"]["message"]["id"], "17")
        self.invoke(*ACC, "watch", "--chat", CHAT, "--edits", "--limit", "1", "--timeout", "3")
        (self.home / "watch-events").unlink()
        (self.home / "emit").unlink()
        after = self.read("--mentions", "--cursor", prior["meta"]["next_cursor"])
        self.assertEqual(after["data"]["message"]["id"], "14")
        self.assertNotEqual(after["data"]["event_id"], row["data"]["event_id"])
        self.assertTrue(after["meta"]["replayed"])

    def test_bad_scope_does_not_attach_handlers(self):
        for flags in (("--mentions", "--consumer", "one"), ("--chat", CHAT, "--cursor", "bad"),
                      ("--chat", CHAT, "--consumer", "invalid name")):
            result = self.invoke(*ACC, "watch", *flags, "--timeout", "1", code=1)
            self.assertEqual(result["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.read("--cursor", "broken", code=1)["error"]["code"], "INVALID_CURSOR")
        self.assertFalse((self.home / "handlers").exists())
