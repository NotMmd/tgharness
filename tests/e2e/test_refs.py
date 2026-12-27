from .base import OfflineCase


REF = "m1:202:-1001234567890:42:7"
LINK = "https://t.me/example/7/42"


class ReferenceTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.work = ("--agent", "--account", "work")

    def test_inspect_native_link_and_ref_across_processes(self):
        cmd = (*self.work, "--view", "detail", "inspect")
        first = self.invoke(*cmd, "-1001234567890", "42")
        self.assertEqual(first["meta"]["transport"], "direct")
        self.assertEqual(first["data"]["ref"], REF)
        self.assertEqual(first["data"]["file"]["name"], "file-42.pdf")
        self.start_server()
        for target in (REF, LINK):
            again = self.invoke(*cmd, target)
            self.assertEqual(again["meta"]["transport"], "ipc")
            self.assertEqual(first["data"], again["data"])
        self.assertFalse((self.home / "streams").exists())

    def test_recheck_identity_topic_and_gaps(self):
        self.start_server()
        for value, reason in [(REF[:-1]+"8", "TOPIC_MISMATCH"), ("42", "INVALID_REF"),
                              ("msg_missing", "REF_EXPIRED"), (REF.replace(":42:", ":40:"), "NOT_FOUND"),
                              (REF.replace(":42:", ":51:"), "TARGET_MISMATCH")]:
            with self.subTest(reason=reason):
                self.assertEqual(self.invoke(*self.work, "inspect", value, code=1)["error"]["code"], reason)
        self.assertEqual(self.invoke("--account", "home", "inspect", REF, code=1)["error"]["code"], "REF_ACCOUNT_MISMATCH")
        (self.home / "switched").touch()
        self.assertEqual(self.invoke(*self.work, "inspect", REF, code=1)["error"]["code"], "REF_ACCOUNT_MISMATCH")

    def test_history_ref_budget_and_scope(self):
        self.start_server()
        cmd = (*self.work, "--view", "brief", "history", "@example")
        ordinary = self.invoke(*cmd)
        self.assertNotIn("ref", ordinary["data"][0])
        page = self.invoke(*cmd, "--refs", "--max-bytes", "520")
        self.assertEqual(page["data"][0]["ref"], REF.replace(":42:", ":49:"))
        import json
        self.assertLessEqual(len(json.dumps(page["data"], ensure_ascii=False, separators=(",", ":")).encode()), 520)
        self.assertEqual(self.invoke(*cmd, "--refs", "--scheduled", code=1)["error"]["code"], "INVALID_ARGUMENT")
        self.assertEqual(self.invoke(*self.work, "inspect", page["data"][0]["ref"])["data"], page["data"][0])
        self.assertEqual(self.invoke("--all-accounts", "inspect", REF, code=1)["error"]["code"], "INVALID_ARGUMENT")

    def test_consume_in_media_and_replies(self):
        self.start_server()
        for value in (LINK, REF):
            info = self.invoke(*self.work, "media-info", value)
            self.assertEqual(info["data"]["file"]["size"], 9000)
            self.assertEqual(self.invoke(*self.work, "replies", value)["meta"]["source"]["message_id"], "42")
        self.assertEqual(self.invoke(*self.work, "download", REF, code=1)["error"]["code"], "READ_ONLY")
        self.assertEqual(self.invoke("--account", "home", "download", REF, code=1)["error"]["code"], "REF_ACCOUNT_MISMATCH")
        self.assertFalse((self.home / "streams").exists())
        self.assertEqual(self.invoke("--account", "work", "download", REF)["data"]["size"], 9000)

    def test_mixed_or_unverified_address_is_rejected(self):
        self.start_server()
        for op in ("inspect", "media-info", "replies", "download"):
            with self.subTest(op=op):
                res = self.invoke("--account", "work", op, REF, "42", code=1)
                self.assertEqual(res["error"]["code"], "INVALID_REF")
        self.assertFalse((self.home / "streams").exists())

    def test_refs_respect_full_token_envelope(self):
        import sys
        from pathlib import Path
        if not (Path(sys.prefix) / "share/tgharness/o200k_base.json").exists():
            self.skipTest("optional tokenizer not prepared")
        self.start_server()
        args = (*self.work, "history", "@example", "--refs", "--fields", "caption", "--max-tokens", "440")
        page = self.invoke(*args)
        self.assertLessEqual(page["meta"]["tokens"], 440)
        self.assertTrue(page["meta"]["next_cursor"])
        second = self.invoke(*args, "--cursor", page["meta"]["next_cursor"])
        self.assertEqual(second["data"][0]["ref"], f"m1:202:-1001234567890:{49 - len(page['data'])}:7")
        self.assertEqual(set(page["data"][0]), {"caption", "ref"})
