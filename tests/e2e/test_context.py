from .base import OfflineCase


class ContextTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_resolve_checks_both_link_types(self):
        self.start_server()
        for link in ("https://t.me/example/42", "https://t.me/c/1234567890/7/42"):
            result = self.invoke("--account", "work", "resolve", link)
            self.assertEqual(result["meta"]["transport"], "ipc")
            self.assertEqual(result["data"]["chat"]["id"], "-1001234567890")
            self.assertEqual(result["data"]["message_id"], "42")
            self.assertEqual(result["data"]["topic_id"], "7")
        for url, code in [("https://t.me/example/8/42", "TOPIC_MISMATCH"),
                          ("https://t.me/example/40", "NOT_FOUND"),
                          ("https://t.me/example/51", "TARGET_MISMATCH")]:
            self.assertEqual(self.invoke("resolve", url, code=1)["error"]["code"], code)

    def test_partial_context_direct_and_daemon(self):
        (self.home / "context-gap").touch()
        args = ("--json", "--view", "detail", "context", "https://t.me/example/7/42",
                "--parents", "3", "--around", "2")
        direct = self.invoke("--direct", *args)
        self.start_server()
        ipc = self.invoke(*args)
        self.assertEqual(direct["data"], ipc["data"])
        self.assertEqual(ipc["meta"]["transport"], "ipc")
        self.assertTrue(ipc["meta"]["partial"])
        result = ipc["data"]
        self.assertEqual(result["target"]["file"]["name"], "file-42.pdf")
        self.assertEqual(result["target"]["id"], "42")
        self.assertEqual([item["id"] for item in result["parents"]], ["41"])
        self.assertEqual(result["unavailable"], [{"role": "parent", "id": "40", "code": "NOT_FOUND"}])
        self.assertEqual([item["id"] for item in result["after"]], ["43", "44"])
        self.assertEqual(result["before"], [])
        self.assertEqual(result["senders"][result["target"]["sender_id"]]["name"], "مینا")
        self.assertFalse((self.home / "writes").exists())

    def test_target_only_and_bounds(self):
        url = "t.me/c/1234567890/42"
        result = self.invoke("context", url, "--around", "0", "--parents", "0")
        self.assertEqual(result["meta"]["view"], "brief")
        self.assertFalse(result["meta"]["partial"])
        self.assertNotIn("file", result["data"]["target"])
        self.assertEqual(result["data"]["parents"], [])
        for arg in ("--parents", "--around"):
            self.assertEqual(self.invoke("context", url, arg, "200", code=1)["error"]["code"], "INVALID_ARGUMENT")

    def test_bundle_scoped_sequence_and_album(self):
        (self.home / "bundle").touch()
        args = ("--agent", "--account", "work", "context", "https://t.me/example/7/42", "--bundle", "--around", "4")
        direct = self.invoke("--direct", *args)
        self.start_server()
        reply = self.invoke(*args)
        self.assertEqual(reply["meta"]["transport"], "ipc")
        self.assertFalse(reply["meta"]["partial"], reply)
        d = reply["data"]
        self.assertEqual(d, direct["data"])
        self.assertEqual(d["target"]["quote"], {"text": "نقل 👋", "position_utf16": 3, "is_manual": True})
        self.assertEqual(d["topic"], {"topic_id": "7", "name": "پروژه"})
        self.assertEqual(d["sequence_ids"], ["41", "42", "43"])
        self.assertEqual([m["id"] for m in d["parents"]], ["38"])
        self.assertEqual([m["id"] for m in d["before"] + d["after"]], ["41", "43"])
        self.assertEqual(d["album"]["message_ids"], ["42", "43", "45"])
        self.assertEqual([m["id"] for m in d["album"]["members"]], ["45"])
        self.assertEqual(d["album"]["coverage"], "visible_members_only")
        self.assertEqual(d["target"]["file"]["size"], 9000)
        for private in ("FILE_FIXTURE", "PRIVATE_FIXTURE", "PRIVATE_OTHER"):
            self.assertNotIn(private, str(d))
        self.assertFalse((self.home / "streams").exists())
        self.assertFalse((self.home / "writes").exists())
        self.assertEqual((self.home / "bundle-window").read_text().splitlines(), ["19", "19"])

    def test_bundle_missing_parent_and_flood(self):
        args = ("context", "https://t.me/example/7/42", "--bundle", "--around", "4")
        (self.home / "context-gap").touch()
        result = self.invoke(*args)
        d = result["data"]
        self.assertTrue(result["meta"]["partial"])
        self.assertIn({"role": "parent", "id": "40", "code": "NOT_FOUND"}, d["unavailable"])
        self.assertEqual(d["target"]["caption"], "👋 می‌رسیم")
        self.assertEqual(d["target"]["file"]["name"], "file-42.pdf")
        self.assertEqual(d["before"], [])  # 41 is already an explicit parent
        self.assertEqual(d["sequence_ids"][:2], ["41", "42"])
        (self.home / "bundle-flood").touch()
        partial = self.invoke(*args)
        self.assertEqual(partial["meta"]["telegram_wait_seconds"], 45)
        self.assertEqual(partial["data"]["target"], d["target"])
        self.assertIn({"role": "topic", "code": "SKIPPED"}, partial["data"]["unavailable"])
        self.assertFalse((self.home / "streams").exists())

    def test_bundle_forum_header_and_external_parent(self):
        (self.home / "bundle").touch()
        for mid, codes in [(46, []), (47, ["EXTERNAL_REPLY"]), (48, ["TOPIC_MISMATCH"])]:
            result = self.invoke("context", f"https://t.me/example/7/{mid}", "--bundle", "--around", "0")
            d = result["data"]
            self.assertEqual(d["parents"], [])
            self.assertEqual([g["code"] for g in d["unavailable"]], codes)
            self.assertEqual(d["sequence_ids"], [str(mid)])
            if mid != 48:
                self.assertNotIn("reply_to", d["target"])
            self.assertNotIn("PRIVATE_OTHER", str(d))

    def test_bundle_cost(self):
        from tgharness.core.limits import cost
        self.assertEqual(cost("context", {}), 1)
        self.assertEqual(cost("context", {"bundle": True}), 6)
        self.assertEqual(cost("mcp_read", {"op": "context", "inputs": {"bundle": True, "parents": 8}}), 12)

    def test_bundle_pause_service_and_unknown_author(self):
        from datetime import timedelta
        from support.fake_telegram import rich_message
        from tgharness.operations.context import _adjacent, _same_source
        a, b = rich_message(42), rich_message(43)
        b.date = a.date + timedelta(seconds=120)
        self.assertTrue(_adjacent(a, b))
        self.assertFalse(_adjacent(b, a))
        b.date += timedelta(seconds=1)
        self.assertFalse(_adjacent(a, b))
        b.date = a.date
        b.service = True
        self.assertFalse(_adjacent(a, b))
        b.from_user = None
        self.assertFalse(_same_source(a, b))
        a.from_user = None
        self.assertFalse(_same_source(a, b))

    def test_private_link_routes_without_reading_neighbors(self):
        cmd = ("--agent", "--account", "work", "resolve")
        url = "t.me/c/1234567890/7/42"
        direct = self.invoke("--direct", *cmd, url)["data"]
        self.assertEqual(direct.get("kind"), "topic_message")
        self.assertEqual(direct["access"], "private_link")
        self.start_server()
        ipc = self.invoke(*cmd, "https://t.me/c/1234567890/42?thread=7")["data"]
        self.assertEqual(direct, ipc)
        actions = {r["op"]: r["args"] for r in ipc["actions"]}
        self.assertEqual(set(actions), {"inspect", "thread", "replies", "media_info", "album"})
        self.assertEqual(actions["thread"], {"chat_id": "-1001234567890", "topic_id": 7})
        self.assertEqual(actions["inspect"], {"chat_id": "-1001234567890", "message_id": 42})
        public = self.invoke(*cmd, "t.me/example/60?single")["data"]
        self.assertEqual(public["access"], "public_link")
        self.assertNotIn("media_info", [r["op"] for r in public["actions"]])
        self.assertNotIn("caption", str(ipc))
        self.assertFalse((self.home / "writes").exists())
        self.assertFalse((self.home / "streams").exists())

    def test_comment_destination_and_membership(self):
        cmd = ("--agent", "--account", "work")
        url = "t.me/channel/66?comment=43"
        direct = self.invoke("--direct", *cmd, "resolve", url)["data"]
        self.start_server()
        private = "https://t.me/c/1111111111/66?comment=43"
        route = self.invoke(*cmd, "resolve", private)["data"]
        self.assertEqual(route["kind"], "comment")
        self.assertEqual(route["chat"]["id"], "-1001234567890")
        self.assertEqual(route["message_id"], "43")
        self.assertEqual(route["source"], {"chat_id": "-1001111111111", "message_id": "66"})
        self.assertEqual(route["root"], {"chat_id": "-1001234567890", "message_id": "42"})
        self.assertEqual(route["actions"], direct["actions"])
        actions = {row["op"]: row["args"] for row in route["actions"]}
        self.assertEqual(actions["inspect"]["message_id"], 43)
        self.assertEqual(actions["replies"], {"chat_id": "-1001234567890", "message_id": 42})
        context = self.invoke(*cmd, "context", private, "--around", "0", "--parents", "0")
        self.assertEqual(context["data"]["target"]["id"], "43")
        self.assertEqual(self.invoke(*cmd, "inspect", url)["data"]["id"], "43")
        for mid in (42, 45, 46):
            bad = self.invoke(*cmd, "resolve", f"t.me/channel/66?comment={mid}", code=1)
            self.assertEqual(bad["error"]["code"], "COMMENT_MISMATCH")
            self.assertIsNone(bad["data"])
        self.assertFalse((self.home / "streams").exists())
        self.assertFalse((self.home / "writes").exists())