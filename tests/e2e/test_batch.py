import json
import subprocess

from .base import OfflineCase, TIMEOUT
from tgharness.core import limits

CHAT = "-1001234567890"
PAGE = {"id": "latest", "op": "history", "args": {"chat_id": CHAT, "limit": 2}}
WHO = {"id": "who", "op": "identity"}


class BatchCLI(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.session = self.home / "sessions" / "office.session"

    def pipe(self, requests, *, flags=("--account", "work"), code=0):
        raw = requests if isinstance(requests, str) else json.dumps({"requests": requests})
        options = dict(self.options)
        del options["stdin"]
        proc = subprocess.run([*self.cli, "--agent", "--json", *flags, "batch"], input=raw,
                              timeout=TIMEOUT, **options)
        self.assertEqual((proc.returncode, proc.stderr), (code, ""), proc.stdout)
        return json.loads(proc.stdout)

    def test_configured_batch_reaches_daemon(self):
        import yaml
        cfg = yaml.safe_load(self.config.read_text())
        cfg["harness"].update(batch_items=10, batch_item_bytes=200000)
        self.config.write_text(yaml.safe_dump(cfg))
        limits.configure(self.session, {"burst": 12})
        self.start_server()
        result = self.pipe([dict(WHO, id=str(i), max_bytes=200000) for i in range(9)])
        self.assertEqual(result["meta"]["transport"], "ipc")
        self.assertEqual(result["meta"]["success_count"], 9, result)

    def test_direct_and_ipc_order_quota(self):
        limits.configure(self.session, {"burst": 8, "connections": 1})
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            result = self.pipe([PAGE, WHO])
            self.assertEqual(result["meta"]["transport"], transport)
            self.assertEqual(result["meta"]["account"], "work")
            self.assertFalse(result["meta"]["partial"])
            msgs, me = result["data"]
            self.assertEqual([msgs["id"], me["id"]], ["latest", "who"])
            self.assertEqual([r["id"] for r in msgs["data"]], ["49", "48"])
            self.assertEqual(me["data"]["id"], "202")
        remaining = limits.status(self.session)["remaining"]
        self.assertEqual((remaining["read"], remaining["connections"]), (26, 0))


    def test_mixed_bounds_and_chats(self):
        limits.configure(self.session, {"burst": 8})
        self.start_server()
        result = self.pipe([dict(PAGE, args={"chat_id": "@example", "limit": 1}),
                            {"id": "missing", "op": "inspect", "args": {"chat_id": CHAT, "message_id": 40}},
                            {"id": "large", "op": "messages", "max_bytes": 1024,
                             "args": {"chat_id": CHAT, "message_ids": [42, 43, 44], "view": "detail"}},
                            dict(WHO, id="bad", timeout_ms=True), WHO])
        self.assertEqual([i["id"] for i in result["data"]], ["latest", "missing", "large", "bad", "who"])
        self.assertEqual([(i["error"] or {}).get("code") for i in result["data"]],
                         [None, "NOT_FOUND", "ITEM_TOO_LARGE", "INVALID_ARGUMENT", None])
        self.assertTrue(result["meta"]["partial"])
        self.assertEqual(result["meta"]["success_count"], 2)
        self.assertTrue(result["data"][0]["meta"]["next_cursor"])

    def test_suggested_stop_on_batch_and_oversized_item(self):
        self.start_server()
        item = {"id": "one", "op": "messages", "max_bytes": 1024,
                "args": {"chat_id": CHAT, "message_ids": [42, 43, 44], "view": "detail"}}
        failed = self.pipe([item], code=1)
        self.assertEqual(failed["error"]["code"], "BATCH_FAILED")
        self.assertEqual(failed["error"].get("suggested_action"), {"op": "stop"})
        child = failed["data"][0]["error"]
        self.assertEqual(child["code"], "ITEM_TOO_LARGE")
        self.assertEqual(child["suggested_action"], {"op": "stop"})
        self.assertNotIn("reduce limit", child["next_action"].lower())

    def test_reject_writes_recursion_and_escalation(self):
        bad = ["batch", "mcp_batch", "send", "raw", "download", "limits_set", "call", "agent_write"]
        result = self.pipe([{"id": x, "op": x} for x in bad], code=1)
        self.assertEqual(result["meta"]["failure_count"], 8)
        denied = self.pipe([dict(WHO, id=str(n), args={key: val}) for n, (key, val) in enumerate([
            ("account", "home"), ("no_rate_limit", True), ("_skip_local_limit", True), ("_allowed", ["*"]),
            ("execute", "x"), ("allowed", ["*"]), ("requests", [WHO])])], code=1)
        self.assertEqual(denied["meta"]["failure_count"], 7)
        self.assertFalse((self.home / "writes").exists())
        self.assertEqual(limits.status(self.session)["remaining"]["read"], 30)

    def test_invalid_envelope_before_contact(self):
        for body in ([], [WHO, WHO], [dict(WHO, id=str(i)) for i in range(9)],
                     '{"requests":[],"requests":[{"id":"a","op":"identity"}]}',
                     '{"requests":[],"allowed":["*"]}', " " * 65537, "{PRIVATE"):
            err = self.pipe(body, code=2)
            self.assertNotIn("PRIVATE", str(err))
        for flags in ((), ("--all-accounts",), ("--account", "work", "--no-rate-limit")):
            self.pipe([WHO], flags=flags, code=2)
        self.assertFalse(self.home.joinpath("sessions", ".tgharness-limits").exists())

    def test_focus_with_identity_keeps_bound_account(self):
        self.start_server()
        (self.home / "bundle").touch()
        args = dict(link=f"m1:202:{CHAT}:42:7", focus="quote")
        reply = self.pipe([WHO, dict(id="quote", op="context", args=args)])
        self.assertTrue(all(row["ok"] for row in reply["data"]), reply)
        self.assertEqual(reply["data"][1]["data"]["target"]["quote"]["text"], "نقل 👋")
        self.assertEqual(limits.status(self.session)["remaining"]["read"], 26)
        self.assertFalse((self.home / "bundle-window").exists())

    def test_bundle_batch_quota_and_scope(self):
        self.start_server()
        (self.home / "bundle").touch()
        args = {"link": "https://t.me/example/7/42", "bundle": True, "parents": 1, "around": 10}
        batch = self.pipe([{"id": "one", "op": "context", "args": args}])
        self.assertEqual(batch["meta"]["transport"], "ipc")
        self.assertEqual(batch["data"][0]["data"]["sequence_ids"], ["41", "42", "43"])
        self.assertEqual((self.home / "bundle-window").read_text().splitlines(), ["21"])
        self.assertEqual(limits.status(self.session)["remaining"]["read"], 25)
