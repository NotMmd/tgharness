import subprocess

from .base import OfflineCase, TIMEOUT


class DiscoveryCLI(OfflineCase):
    def test_suggested_receipt_never_repeats_a_write(self):
        self.configure()
        self.start_server()
        argv = ("--agent", "--account", "work", "send", "@example", "lost")
        key = self.invoke(*argv, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        err = self.invoke(*argv, "--execute", key, code=1)["error"]
        self.assertEqual(err["code"], "OUTCOME_UNKNOWN")
        action = err["suggested_action"]
        self.assertEqual(action, {"op": "receipt", "input": {"plan_id": key}})
        receipt = self.invoke("--agent", action["op"], action["input"]["plan_id"])
        self.assertEqual(receipt["data"]["status"], "outcome_unknown")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_suggested_page_fix_direct_ipc_and_single_item_stop(self):
        self.configure()
        prefix = ("--agent", "--account", "work")
        self.invoke(*prefix, "limits-set", "--read", "1")
        command = (*prefix, "--view", "brief", "history", "@example")
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            reply = self.invoke(*command, "--limit", "350", code=1)
            self.assertEqual(reply["meta"]["transport"], transport)
            error = reply["error"]
            self.assertEqual(error["code"], "PAGE_OVER_BUDGET")
            self.assertEqual(error.get("suggested_action"), {"op": "history", "patch": {"limit": 100}})
            self.assertNotIn("@example", str(error))
        limit = error["suggested_action"]["patch"]["limit"]
        self.assertTrue(self.invoke(*command, "--limit", str(limit))["ok"])
        err = self.invoke(*command, code=1)["error"]
        self.assertEqual(err["suggested_action"], {"op": "wait", "retry_after": err["retry_after"]})
        single = self.invoke("--agent", "--account", "home", "--view", "brief", "history", "123",
                             "--max-bytes", "2", code=1)["error"]
        self.assertEqual(single["code"], "ITEM_TOO_LARGE")
        self.assertEqual(single["suggested_action"], {"op": "stop"})

    def test_local_and_filtered(self):
        self.config.write_text("telegram: [PRIVATE_BROKEN")
        self.socket.touch()
        result = self.invoke("--agent", "--json", "--request-id", "abc", "commands")
        self.assertEqual(result["meta"]["transport"], "local")
        self.assertEqual(result["meta"]["request_id"], "abc")
        names = [row["name"] for row in result["data"]]
        self.assertEqual(names, sorted(set(names)))
        self.assertEqual(len(names), result["meta"]["count"])
        self.assertTrue({"history", "account status", "send", "search-global", "commands"} <= set(names))
        self.assertFalse({"python", "call", "approve", "raw", "account login", "download", "money"} & set(names))
        self.assertNotIn("PRIVATE_BROKEN", str(result))
        self.assertNotIn("input_schema", str(result))
        filtered = self.invoke("--json", "commands", "search", "--effect", "read")
        self.assertTrue({"search", "search-global"} <= {s["name"] for s in filtered["data"]})
        writes = self.invoke("commands", "--effect", "reviewed_write")["data"]
        self.assertEqual([x["name"] for x in writes], ["cancel-scheduled", "clear-draft", "close-poll", "copy-message", "delete-message", "edit-message",
                                                       "forward-message", "manage-folder", "manage-topic", "miniapp-run", "react", "reschedule",
                                                       "save-draft", "save-message", "schedule", "send", "send-album", "send-media", "send-poll", "send-rich", "upload"])
        self.assertFalse(list(self.home.rglob("*.session*")))

    def pipe(self, data, *flags, code=0):
        opts = {k: v for k, v in self.options.items() if k not in ("stdin", "encoding")}
        result = subprocess.run([*self.cli, "--agent", "--json", "--account", "work", "send", "@example",
                                 *flags], input=data, timeout=TIMEOUT, **opts)
        self.assertEqual(result.returncode, code, result.stdout)
        self.assertEqual(result.stderr, b"")
        import json
        return json.loads(result.stdout)

    def test_multiline_text(self):
        self.configure()
        text = "  سلام 👋\r\n--execute متن نیست؟\nخط دوم  \n"
        result = self.pipe(text.encode(), "--text-stdin", "--dry-run")
        self.assertEqual(result["data"]["effect"]["text"], text)
        self.start_server()
        other = self.pipe(text.encode(), "--text-stdin", "--dry-run")
        self.assertEqual(other["data"]["effect"], result["data"]["effect"])
        self.assertEqual(other["meta"]["transport"], "ipc")
        self.assertFalse((self.home / "writes").exists())

    def test_invalid_stdin_is_local(self):
        for data in [b"", b" \n", b"PRIVATE\xff", b"x" * 4097, b"x" * 16385]:
            output = self.pipe(data, "--text-stdin", "--dry-run", code=2)
            self.assertEqual(output["error"]["code"], "INVALID_ARGUMENT")
            self.assertNotIn("PRIVATE", str(output))
        for flags in [("PRIVATE", "--text-stdin"), ()]:
            output = self.pipe(b"hi", *flags, "--dry-run", code=2)
            self.assertNotIn("PRIVATE", str(output))
        self.assertFalse(self.config.exists())

    def test_batch_example_respects_config(self):
        import json
        self.configure()
        self.config.write_text(self.config.read_text() + "  batch_items: 1\n")
        example = self.invoke("--agent", "--json", "examples", "batch")["data"][0]
        self.assertEqual(len(example["input"]["requests"]), 1)
        self.assertEqual(json.loads(example["stdin"])["requests"], example["input"]["requests"])

    def test_schema_and_examples_without_credentials(self):
        self.config.write_text("telegram: [PRIVATE_BROKEN")
        self.socket.touch()
        doc = self.invoke("--agent", "--json", "schema", "history")["data"]
        self.assertEqual(doc["input_schema"]["properties"]["limit"]["maximum"], 1000)
        self.assertEqual(doc["input_schema"]["required"], ["chat_id"])
        self.assertEqual(doc["effect"], "read")
        self.assertIn("cursor", doc["input_schema"]["properties"])
        self.assertEqual(self.invoke("schema", "account", "status")["data"]["name"], "account status")
        self.assertEqual(self.invoke("schema", "account status")["data"]["name"], "account status")
        examples = self.invoke("--agent", "--json", "examples", "send")["data"]
        self.assertTrue(any("--text-stdin" in ex["argv"] and ex.get("stdin") for ex in examples))
        self.assertTrue(all("--dry-run" in ex["argv"] and "--execute" not in ex["argv"] for ex in examples))
        denied = self.invoke("--json", "schema", "python", code=1)
        self.assertEqual(denied["error"]["code"], "UNKNOWN_COMMAND")
        self.assertNotIn("PRIVATE_BROKEN", str(denied))
        self.assertFalse(list(self.home.rglob("*.session*")))

    def test_json_help_version_and_repair(self):
        for args in [("--help",), ("--version",), ("send", "--help")]:
            result = self.invoke("--json", "--request-id", "local", *args)
            self.assertEqual(result["meta"]["request_id"], "local")
            self.assertEqual(result["meta"]["transport"], "local")
        err = self.invoke("--json", "history", "PRIVATE", "--limit", "PRIVATE", code=2)["error"]
        self.assertNotIn("PRIVATE", str(err))
        self.assertIn("examples history", err["next_action"])
        err = self.invoke("--json", "send", "@example", "PRIVATE", "--text-stdin", code=2)["error"]
        self.assertIn("examples send", err["next_action"])
        self.assertNotIn("PRIVATE", str(err))

    def test_examples_execute_without_writes(self):
        self._exercise_examples(reviewed=False)

    def test_examples_review_without_writes(self):
        self._exercise_examples(reviewed=True)

    def _exercise_examples(self, *, reviewed):
        from tgharness.cli import build_parser
        from tgharness.core.discovery import catalog, examples
        self.configure()
        outbox = self.home / "outbox"
        outbox.mkdir()
        from .test_send_media import sample
        (outbox / "clip.mp4").write_bytes(sample("mp4"))
        (outbox / "sample.png").write_bytes(sample("png"))
        (outbox / "report.pdf").write_bytes(b"offline file")
        key = self.invoke("--agent", "--account", "work", "send", "@example", "hello", "--dry-run")["data"]["plan_id"]
        self.start_server(events="work" if not reviewed else None)
        # Previews and reads together exceed one fixture's rolling minute. Use
        # separate isolated accounts, keep admission enabled and change policy last.
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12", "--read", "120")
        parser = build_parser()
        names = [name for name, (mode, _) in catalog().items() if (mode == "reviewed_write") == reviewed]
        self.assertTrue(names)
        for name in sorted(names, key=lambda name: name == "limits-set"):
            for item in examples(parser, name):
                with self.subTest(command=name):
                    argv = item["argv"][1:]
                    if name == "receipt":
                        argv[-1] = key  # substitute the pending plan in this private test config
                    if "stdin" in item:
                        self.options["stdin"] = None
                        self.options["input"] = item["stdin"]
                    try:
                        self.assertTrue(self.invoke(*argv)["ok"])
                    finally:
                        self.options.pop("input", None)
                        self.options["stdin"] = subprocess.DEVNULL
        self.assertFalse((self.home / "writes").exists())
