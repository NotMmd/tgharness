from .base import OfflineCase


class ReceiptTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        # Tests exercise rapid competing claims independently of burst pacing.
        self.invoke("--agent", "--account", "work", "limits-set", "--burst", "12")
        self.send = ("--agent", "--account", "work", "send", "@example", "سلام", "--topic", "7",
                     "--reply-to", "42", "--silent")

    def test_competing_folder_creates_cannot_replace_first(self):
        self.start_server()
        cmd = ("--agent", "--account", "work", "manage-folder", "create", "--peer-id", "73", "--title")
        keys = [self.invoke(*cmd, title, "--dry-run")["data"]["plan_id"] for title in ("A", "B")]
        for key in keys:
            self.approve(key)
        created = self.invoke(*cmd, "A", "--execute", keys[0])["data"]
        self.assertEqual(created["folder_id"], 3)
        result = self.invoke(*cmd, "B", "--execute", keys[1], code=1)
        self.assertEqual(result["error"]["code"], "SCOPE_CHANGED")
        self.assertEqual(self.invoke("receipt", keys[1])["data"]["status"], "invalidated")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["update:3"])

    def test_read_only(self):
        self.assertEqual(self.invoke("--agent", "me")["data"]["id"], 101)
        for args in [self.send[:6], ("send", "@example", "hi"), ("--agent", "delete", "1", "2"),
                     ("--agent", "python", "return 1"), ("--agent", "account", "disable", "work")]:
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "READ_ONLY")
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_preview_pins_the_read_not_just_the_plan(self):
        a = ("--agent", "--account", "work")
        original = self.invoke("--direct", *a, "inspect", "@example", "47", "--with-version")["data"]
        v = original["target_version"]
        self.assertRegex(v, "^[0-9a-f]{32}$")
        self.start_server()
        second = self.invoke(*a, "--view", "auto", "inspect", original["ref"], "--with-version")["data"]
        self.assertEqual(v, second["target_version"])
        self.assertNotIn("target_version", self.invoke(*a, "inspect", original["ref"])["data"])
        cmd = (*a, "send", "@example", "سلام", "--topic", "7", "--expect-version", v, "--dry-run")
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "INVALID_ARGUMENT")
        ok = self.invoke(*cmd, "--reply-to", "47")["data"]
        self.assertEqual(ok["effect"]["expect_version"], v)
        self.assertNotIn(original["caption"], str(ok))
        (self.home / "edited").touch()
        for mid in ("47", "42"):
            failed = self.invoke(*cmd, "--reply-to", mid, code=1)
            self.assertEqual(failed["error"]["code"], "TARGET_CHANGED")
            self.assertNotIn("PRIVATE_EDIT", str(failed))
            self.assertNotIn("plan_id", str(failed))
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_approval_rechecks_after_operator_input(self):
        self.start_server()
        trace = self.home / "trace-context"
        trace.touch()
        v = self.invoke("--account", "work", "inspect", "@example", "47", "--with-version")["data"]["target_version"]
        cmd = (*("47" if x == "42" else x for x in self.send), "--expect-version", v)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        (self.home / "edited").touch()
        self.approve(key, code=1)
        self.assertEqual(trace.read_text().splitlines(), ["47", "topic:7", "47", "47"])
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_execution_invalidates_even_if_content_is_restored(self):
        self.start_server()
        v = self.invoke("--account", "work", "inspect", "@example", "47", "--with-version")["data"]["target_version"]
        cmd = (*("47" if x == "42" else x for x in self.send), "--expect-version", v)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "edited").touch()
        self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "TARGET_CHANGED")
        (self.home / "edited").unlink()
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
        self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_last_check_after_claim_prevents_a_late_reply(self):
        self.start_server()
        v = self.invoke("--account", "work", "inspect", "@example", "42", "--with-version")["data"]["target_version"]
        cmd = (*self.send, "--expect-version", v)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "guard-race").touch()
        result = self.invoke(*cmd, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "TARGET_CHANGED")
        self.assertNotIn("PRIVATE_LATE_EDIT", str(result))
        receipt = self.invoke("receipt", key)["data"]
        self.assertEqual(receipt["status"], "not_applied")
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_final_read_failure_records_no_write_and_wait(self):
        self.start_server()
        version = self.invoke("--account", "work", "inspect", "@example", "42", "--with-version")["data"]["target_version"]
        cmd = (*self.send, "--expect-version", version)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "guard-race").touch()
        (self.home / "guard-flood").touch()
        result = self.invoke(*cmd, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "TARGET_UNAVAILABLE")
        self.assertEqual(result["meta"]["telegram_wait_seconds"], 45)
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "not_applied")
        self.assertFalse((self.home / "writes").exists())

    def test_guarded_success_cannot_drop_the_guard_or_reuse_approval(self):
        self.start_server()
        v = self.invoke("--account", "work", "inspect", "@example", "42", "--with-version")["data"]["target_version"]
        cmd = (*self.send, "--expect-version", v)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        self.assertEqual(self.invoke(*self.send, "--execute", key, code=1)["error"]["code"], "SCOPE_CHANGED")
        trace = self.home / "trace-context"
        trace.touch()
        self.assertEqual(self.invoke(*cmd, "--execute", key)["data"]["status"], "verified")
        self.assertEqual(trace.read_text().splitlines(), ["topic:7", "42", "42", "101"])
        self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 1)

    def test_guarded_history_and_focus_match_exact_inspection(self):
        self.start_server()
        a = ("--agent", "--account", "work", "--view", "auto")
        page = self.invoke(*a, "history", "@example", "--limit", "5", "--with-version")["data"]
        row = next(r for r in page if r["id"] == "47")
        v = row["target_version"]
        self.assertNotEqual(v, next(r["target_version"] for r in page if r["id"] == "48"))
        for link in ("t.me/example/7/47", "m1:202:-1001234567890:47:7"):
            ctx = self.invoke(*a, "context", link, "--focus", "quote", "--with-version")["data"]
            self.assertEqual(ctx["target"]["target_version"], v)
        self.assertEqual(self.invoke(*a, "inspect", "@example", "47", "--with-version")["data"]["target_version"], v)
        for selector in (("--account", "home"), ("--account", "work")):
            other = self.invoke(*selector, "inspect", "@example", "47", "--with-version")["data"]["target_version"]
            self.assertEqual(other == v, selector[-1] == "work")
        bad = self.invoke(*a, "history", "@example", "--with-version", "--scheduled", code=1)
        self.assertEqual(bad["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "writes").exists())

    def test_quality_changed_parent_blocks_reply(self):
        self.start_server()
        cmd = tuple("47" if x == "42" else x for x in self.send)
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "edited").touch()
        result = self.invoke(*cmd, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "SCOPE_CHANGED")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "invalidated")
        self.assertFalse((self.home / "writes").exists())

    def test_preview(self):
        for target in [(), ("--all-accounts",), ("--accounts", "home,work")]:
            err = self.invoke("--agent", *target, "send", "@example", "hi", "--dry-run", code=1)
            self.assertEqual(err["error"]["code"], "ACCOUNT_REQUIRED")
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            result = self.invoke(*self.send, "--dry-run")
            self.assertEqual(result["meta"]["transport"], transport)
            self.assertEqual(result["meta"]["account"], "work")
            data = result["data"]
            self.assertEqual(data["status"], "pending")
            self.assertRegex(data["effect"].pop("reply_context"), r"^[0-9a-f]{32}$")
            self.assertEqual(data["effect"], {"operation": "send", "account": "work", "sender_id": "202",
                "target": "@example", "chat_id": "-1001234567890", "text": "سلام", "reply_to": 42,
                "topic": 7, "silent": True, "parse_mode": "disabled", "link_preview": False})
            self.assertTrue(data["expires_at"])
            self.assertTrue(data["plan_id"])
        self.assertFalse((self.home / "writes").exists())

    def test_operator_only(self):
        key = self.invoke(*self.send, "--dry-run")["data"]["plan_id"]
        for flags in (("--agent",), ("--json",), ()):
            self.assertEqual(self.invoke(*flags, "approve", key, code=1)["error"]["code"], "LOCAL_TERMINAL_REQUIRED")
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "pending")
        self.approve(key)
        self.assertEqual(self.invoke("receipt", key)["data"]["status"], "approved")
        self.assertFalse((self.home / "writes").exists())

    def test_execute_and_read_back(self):
        key = self.invoke(*self.send, "--dry-run")["data"]["plan_id"]
        cmd = (*self.send, "--execute", key)
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "APPROVAL_REQUIRED")
        self.approve(key)
        self.start_server()
        for old, new in [("سلام", "متن تازه"), ("work", "home")]:
            self.assertEqual(self.invoke(*(new if a == old else a for a in cmd), code=1)["error"]["code"],
                             "SCOPE_CHANGED")
        output = self.invoke(*cmd)
        self.assertEqual(output["meta"]["transport"], "ipc")
        self.assertEqual(output["data"]["status"], "verified")
        self.assertEqual(output["data"]["sender_id"], "202")
        self.assertEqual(output["data"]["chat_id"], "-1001234567890")
        self.assertEqual(output["data"]["message_id"], "101")
        self.assertEqual(output["data"]["reply_to"], 42)
        self.assertEqual(self.invoke(*cmd, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])
        data = self.invoke("receipt", key)["data"]
        self.assertNotIn("سلام", str(data))
        self.assertEqual(data["status"], "verified")
        self.assertEqual(data["request_id"], output["meta"]["request_id"])

    def test_unverified_and_unknown_are_never_resent(self):
        for text, status in [("wrong-reply", "submitted_unverified"), ("missing", "submitted_unverified"),
                             ("lost", "outcome_unknown")]:
            cmd = tuple(text if word == "سلام" else word for word in self.send)
            key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            result = self.invoke(*cmd, "--execute", key, code=1)
            self.assertEqual(result["data"]["status"], status)
            self.assertFalse(result["error"]["retryable"])
            self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "ALREADY_CLAIMED")
        self.assertEqual(len((self.home / "writes").read_text().splitlines()), 3)

    def test_album_ambiguous_updates_do_not_identify_members(self):
        from types import SimpleNamespace as Obj
        from pyrogram.raw.types import UpdateMessageID
        from tgharness.operations.send_album import _mapped_ids
        parts = [Obj(random_id=i) for i in (1, 2, 3)]
        def mapped(*pairs):
            return _mapped_ids(parts, [UpdateMessageID(random_id=k, id=v) for k, v in pairs])
        self.assertEqual(mapped((2, 15), (1, 11), (3, 22)), [11, 15, 22])
        self.assertEqual(mapped((1, 11), (1, 15), (3, 22)), [None, None, 22])
        self.assertEqual(mapped((1, 11), (2, 11), (3, 22)), [None, None, 22])

    def test_media_receipt_needs_same_attachment_and_caption(self):
        from types import SimpleNamespace as Obj
        from pyrogram.enums import MessageMediaType
        from tgharness.core.receipts import matches
        effect = dict(operation="send_media", chat_id="-123", sender_id="202", media_type="photo",
                      caption="literal", topic=7, reply_to=42)
        sent = Obj(id=11, chat=Obj(id=-123), from_user=Obj(id=202), message_thread_id=7,
                   reply_to_message_id=42, caption="literal", media=MessageMediaType.PHOTO,
                   photo=Obj(file_unique_id="correct"))
        self.assertTrue(matches(Obj(**vars(sent)), effect, 11, sent))
        for change in (dict(photo=None), dict(photo=Obj(file_unique_id="other")),
                       dict(caption="changed"), dict(reply_to_message_id=41), dict(message_thread_id=8)):
            self.assertFalse(matches(Obj(**dict(vars(sent), **change)), effect, 11, sent))

    def test_preview_only_uses_metadata(self):
        folder = self.home / "outbox"
        folder.mkdir()
        with (folder / "large.apk").open("wb") as stream:
            stream.truncate(3000 * 1024**2)
        result = self.invoke("--agent", "--account", "work", "upload", "@example", "large.apk", "--dry-run")
        self.assertEqual(result["data"]["effect"]["file"]["size"], 3000 * 1024**2)
        self.assertFalse((self.home / "writes").exists())

    def test_big_document(self):
        folder = self.home / "outbox"
        folder.mkdir(exist_ok=True)
        with (folder / "build.apk").open("wb") as f:
            f.truncate(109 * 1024**2)
        cmd = ("--agent", "--account", "work", "upload", "@example", "build.apk")
        plan = self.invoke(*cmd, "--dry-run")["data"]
        self.assertEqual(plan["effect"]["file"]["size"], 109 * 1024**2)
        self.assertNotIn("sha256", plan["effect"]["file"])
        key = plan["plan_id"]
        self.approve(key)
        self.start_server()
        self.assertEqual(self.invoke(*cmd, "--execute", key)["data"]["status"], "verified")

    def test_outbox_version_and_readback(self):
        folder = self.home / "outbox"
        folder.mkdir()
        file = folder / "report.txt"
        file.write_bytes(b"original")
        (folder / "alias").symlink_to(self.config)
        cmd = ("--agent", "--account", "work", "upload", "@example")
        for bad in ("../test.yaml", "alias", "https://example.org/file"):
            self.assertEqual(self.invoke(*cmd, bad, "--dry-run", code=1)["error"]["code"], "INVALID_FILE")
        cmd += ("report.txt", "--caption", "گزارش", "--topic", "7", "--reply-to", "42")
        plan = self.invoke(*cmd, "--dry-run")["data"]
        key = plan["plan_id"]
        self.assertEqual(plan["effect"]["file"]["size"], 8)
        self.assertNotIn("original", str(plan))
        self.approve(key)
        file.write_bytes(b"modified")
        self.assertEqual(self.invoke(*cmd, "--execute", key, code=1)["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse((self.home / "writes").exists())
        file.write_bytes(b"original")
        # Metadata has changed even if the original bytes were restored.
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        receipt = self.invoke(*cmd, "--execute", key)["data"]
        self.assertEqual(receipt["status"], "verified")
        self.assertEqual(receipt["file"]["name"], "report.txt")
        self.assertEqual(receipt["file"]["size"], 8)
        self.assertEqual(receipt["verification"], "document_metadata")
        self.assertNotIn("گزارش", str(receipt))
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])

    def test_topic_must_exist_even_if_ordinary_message_exists(self):
        args = ("--agent", "--account", "work", "send", "@example", "hello", "--topic", "8", "--dry-run")
        self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "TARGET_MISMATCH")
        self.assertFalse((self.home / "writes").exists())

    def test_changed_identity_and_destination(self):
        cmd = self.send[:6]
        key = self.invoke(*cmd, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        for name in ("switched", "renamed"):
            marker = self.home / name
            marker.touch()
            result = self.invoke(*cmd, "--execute", key, code=1)
            self.assertEqual(result["error"]["code"], "SCOPE_CHANGED")
            marker.unlink()
        self.assertFalse((self.home / "writes").exists())

    def test_simultaneous_retry(self):
        import subprocess
        import json
        from concurrent.futures import ThreadPoolExecutor
        self.start_server()
        key = self.invoke(*self.send, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        def go(index):
            p = subprocess.run([*self.cli, "--request-id", str(index), *self.send, "--execute", key],
                               timeout=20, **self.options)
            self.assertFalse(p.stderr)
            result = json.loads(p.stdout)
            return result["data"]["status"] if result["ok"] else result["error"]["code"]
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(go, range(2)), ["verified", "ALREADY_CLAIMED"])
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["office -1001234567890"])

    def test_unsafe_socket_blocks_preview(self):
        self.socket.touch()
        self.assertEqual(self.invoke(*self.send, "--dry-run", code=1)["error"]["code"], "UNSAFE_SOCKET")

    def test_message_links_never_become_write_destinations(self):
        self.start_server()
        for link in ("t.me/c/1234567890/42", "https://t.me/+PRIVATE_INVITE", "t.me/example/42?comment=43"):
            err = self.invoke("--agent", "--account", "work", "send", link, "hi", "--dry-run", code=1)
            self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
            self.assertNotIn(link, str(err))
        self.assertFalse((self.home / "writes").exists())

    def test_aggregate_does_not_verify_own_reaction(self):
        self.start_server()
        args = ("--agent", "--account", "work", "react", "@example", "62", "set", "🔥")
        key = self.invoke(*args, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "ignore-reaction").touch()
        result = self.invoke(*args, "--execute", key, code=1)
        self.assertEqual(result["error"]["code"], "SUBMITTED_UNVERIFIED")
        self.assertEqual(result["data"]["mine"], ["👌"])
        self.assertEqual(result["data"]["expected"], ["🔥"])
        self.assertEqual((self.home / "writes").read_text().splitlines(), ["reaction"])
