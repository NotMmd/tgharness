"""Watch over one real socket and the installed fork's dispatcher; no Telegram network."""
import json
import select
import signal
import subprocess

from .base import OfflineCase, TIMEOUT

ACC = ("--agent", "--account", "work")
CHAT = "-1001234567890"


class Watch(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def stream(self, *flags, code=0):
        result = subprocess.run([*self.cli, *ACC, "--request-id", "live", "watch", *flags],
                                timeout=TIMEOUT, **self.options)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertEqual(result.stderr, "")
        self.assertNotIn("PRIVATE", result.stdout)
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertTrue(rows)
        for row in rows:
            self.assertEqual(row["meta"]["request_id"], "live")
            self.assertEqual(row["meta"]["operation"], "watch")
            if row["ok"]:
                self.assertEqual(row["meta"]["transport"], "ipc")
                self.assertEqual(row["meta"]["account"], "work")
        return rows

    def test_two_arrivals_one_subscription(self):
        (self.home / "emit").touch()
        self.start_server(events="work")
        rows = self.stream("--chat", "@example", "--limit", "2", "--timeout", "3")
        self.assertEqual([r["data"]["message"]["id"] for r in rows], ["44", "45"])
        self.assertTrue(all(r["data"]["status"] == "message" and r["data"]["chat_id"] == CHAT for r in rows))
        self.assertEqual(rows[0]["data"]["message"]["ref"], f"m1:202:{CHAT}:44")
        self.assertEqual(rows[1]["data"]["message"]["text"], "second\nline")
        self.assertEqual(self.invoke(*ACC, "limits")["data"]["remaining"]["read"], 29)
        self.assertEqual((self.home / "handlers").read_text().splitlines(), ["office add 1", "office add 2", "office remove 1", "office remove 0"])

    def test_message_filters(self):
        (self.home / "watch-events").touch()
        self.start_server(events="work")
        self.invoke(*ACC, "limits-set", "--burst", "12")
        for flags, expected in ((["--private"], "10"), (["--mentions"], "14"),
                                (["--chat", CHAT, "--replies"], "15"), (["--chat", CHAT, "--files"], "17"),
                                (["--chat", CHAT, "--mentions", "--replies", "--files"], "17"),
                                (["--chat", CHAT, "--edits"], "18")):
            with self.subTest(flags=flags):
                row, = self.stream(*flags, "--timeout", "3", "--limit", "1")
                data = row["data"]
                self.assertEqual(data["status"], "edit" if expected == "18" else "message")
                self.assertEqual(data["message"]["id"], expected)
                self.assertEqual(data["chat_id"], "73" if expected == "10" else CHAT)
                if expected == "17":
                    self.assertEqual(data["message"]["media"], "document")
                    self.assertEqual(data["message"]["caption"], "office")

    def test_edits_reactions_and_only_attributed_deletes(self):
        (self.home / "watch-events").touch()
        self.start_server(events="work")
        rows = self.stream("--chat", CHAT, "--edits", "--reactions", "--deletes", "--timeout", "3", "--limit", "6")
        edit, snapshot, counts, change, first, second = [row["data"] for row in rows]
        self.assertEqual([r["data"]["status"] for r in rows], ["edit", "reaction", "reaction", "reaction", "delete", "delete"])
        self.assertEqual(edit["message"]["text"], "edited")
        self.assertEqual(snapshot["counts"], {"👌": 2, "custom:9007199254740993": 1})
        self.assertTrue(snapshot["partial"])
        self.assertEqual(counts["counts"], snapshot["counts"])
        self.assertNotIn("counts", change)
        self.assertNotIn("actor", change)
        for mid, data in enumerate((snapshot, counts, change, first, second), 19):
            self.assertEqual(data["ref"], f"m1:202:{CHAT}:{mid}")
            self.assertEqual(data["chat_id"], CHAT)
        self.assert_handler("office remove 0")

    def test_invalid_or_missing_scope(self):
        self.start_server(events="work")
        for flags in ((), ("--files",), ("--mentions", "--deletes"), ("--chat", CHAT, "--limit", "0"),
                      ("--chat", CHAT, "--timeout", "301"), ("--chat", CHAT, "--files", "--reactions")):
            with self.subTest(flags=flags):
                row, = self.stream(*flags, code=1)
                self.assertEqual(row["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "handlers").exists())

    def test_flush_before_ctrl_c_and_release(self):
        (self.home / "emit").touch()
        self.start_server(events="work")
        cmd = [*self.cli, *ACC, "watch", "--chat", CHAT, "--new", "--edits", "--reactions"]
        child = subprocess.Popen(cmd, **self.options)
        try:
            self.assertTrue(select.select([child.stdout], [], [], TIMEOUT)[0])
            self.assertEqual(json.loads(child.stdout.readline())["data"]["status"], "edit")
            self.assertIsNone(child.poll())
            child.send_signal(signal.SIGINT)
            out, err = child.communicate(timeout=5)
            self.assertEqual((child.returncode, err), (130, ""))
            for line in out.splitlines():
                self.assertTrue(json.loads(line)["ok"])
            self.assert_handler("office remove 0")
            self.invoke(*ACC, "me")
        finally:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=5)

    def test_timeout_no_cross_chat_and_no_direct(self):
        self.assertEqual(self.stream("--chat", CHAT, code=1)[0]["error"]["code"], "IPC_REQUIRED")
        (self.home / "watch-events").touch()
        self.start_server(events="work")
        self.options["env"]["TGHARNESS_IPC_TIMEOUT"] = "0.5"
        row, = self.stream("--chat", "73", "--deletes", "--timeout", "1")
        self.assertEqual(row["data"], {"status": "timeout", "chat_id": "73"})
        self.assert_handler("office remove 0")

    def test_closed_output_pipe_stops_subscription(self):
        (self.home / "emit").touch()
        self.start_server(events="work")
        cmd = [*self.cli, *ACC, "watch", "--chat", CHAT, "--timeout", "3"]
        with subprocess.Popen(cmd, **self.options) as child:
            child.stdout.close()
            child.wait(timeout=TIMEOUT)
            self.assertEqual((child.returncode, child.stderr.read()), (0, ""))
        self.assert_handler("office remove 0")
