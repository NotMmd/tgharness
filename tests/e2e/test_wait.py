"""Live wait through a private Unix socket, no second session or network."""
import json
import signal
import subprocess

from .base import OfflineCase

ACC = ("--agent", "--account", "work")
CHAT = "-1001234567890"
WAIT = ("wait", "--chat", CHAT, "--timeout", "1")


class Wait(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_daemon_and_opt_in_required(self):
        for flags in ((), ("--direct",)):
            result = self.invoke(*ACC, *flags, *WAIT, code=1)
            self.assertEqual(result["error"]["code"], "IPC_REQUIRED")
        self.assertFalse((self.home / "sessions").exists())
        self.start_server()
        self.assertEqual(self.invoke(*ACC, *WAIT, code=1)["error"]["code"], "EVENTS_DISABLED")
        self.assertEqual(self.invoke("--agent", *WAIT, code=1)["error"]["code"], "ACCOUNT_REQUIRED")
        self.assertFalse((self.home / "handlers").exists())

    def test_first_new_message_from_real_dispatcher(self):
        (self.home / "emit").touch()
        self.start_server(events="work")
        result = self.invoke(*ACC, "--request-id", "event1", "wait", "--chat", "@example", "--timeout", "3")
        self.assertEqual(result["meta"]["request_id"], "event1")
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["meta"]["account"], "work")
        data = result["data"]
        self.assertEqual(data["status"], "message")
        self.assertEqual(data["chat_id"], CHAT)
        self.assertEqual(data["message"]["text"], "خبر 🌱  ")
        self.assertEqual(data["message"]["ref"], "m1:202:" + CHAT + ":44")
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual((self.home / "handlers").read_text().splitlines(), ["office add 1", "office remove 0"])

    def test_timeout_is_not_a_transport_error(self):
        self.start_server(events="work")
        self.options["env"]["TGHARNESS_IPC_TIMEOUT"] = "0.4"
        result = self.invoke(*ACC, *WAIT)
        self.assertEqual(result["data"], {"status": "timeout", "chat_id": CHAT})
        self.assertEqual((self.home / "handlers").read_text().splitlines(), ["office add 1", "office remove 0"])
        self.assertEqual(self.invoke(*ACC, "limits")["data"]["remaining"]["read"], 29)

    def test_reject_disabled_and_invalid_wait(self):
        self.start_server(events="work")
        self.assertEqual(self.invoke("--agent", "--account", "home", *WAIT, code=1)["error"]["code"], "EVENTS_DISABLED")
        for bad in ("0", "301", "-1"):
            self.assertEqual(self.invoke(*ACC, *WAIT[:-1], bad, code=1)["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "handlers").exists())

    def start_wait(self):
        child = subprocess.Popen([*self.cli, *ACC, *WAIT[:-1], "300"], **self.options)
        def cleanup():
            if child.poll() is None:
                child.kill()
            child.communicate(timeout=5)
        self.addCleanup(cleanup)
        self.assert_handler("office add 1")
        return child

    def test_disconnect_releases_handler_and_wait_does_not_hold_slot(self):
        self.start_server(events="work")
        self.invoke(*ACC, "limits-set", "--parallel", "1", "--wait-ms", "0", "--burst", "12")
        child = self.start_wait()
        self.invoke(*ACC, "me")
        self.assertEqual(self.invoke(*ACC, "limits")["data"]["remaining"]["read"], 28)
        child.kill()
        child.communicate(timeout=5)
        self.assert_handler("office remove 0")

    def test_shutdown_interrupts_wait(self):
        server = self.start_server(events="work")
        child = self.start_wait()
        server.send_signal(signal.SIGINT)
        server.wait(timeout=5)  # Do not race fixture cleanup with process exit.
        out, err = child.communicate(timeout=5)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)["error"]["code"], "EVENT_STREAM_LOST")
        self.assert_handler("office remove 0")

    def test_no_updates_veto(self):
        self.options["env"]["TGHARNESS_NO_UPDATES"] = "true"
        self.start_server(events="work")
        self.assertEqual(self.invoke(*ACC, *WAIT, code=1)["error"]["code"], "EVENTS_DISABLED")
        self.assertFalse((self.home / "handlers").exists())

    def test_failed_start_does_not_reopen_session(self):
        lock = self.home / "locked-office"
        lock.touch()
        self.start_server(events="work", work_error="SESSION_BUSY")
        lock.unlink()
        result = self.invoke(*ACC, *WAIT, code=1)
        self.assertEqual(result["error"]["code"], "EVENTS_UNAVAILABLE")
        self.assertFalse((self.home / "handlers").exists())
