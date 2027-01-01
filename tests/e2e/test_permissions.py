from .base import OfflineCase

CHAT = "-1001234567890"
AGENT = ("--agent", "--account", "work")


class PermissionTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_profile_allowlist(self):
        direct = self.invoke("--direct", *AGENT, "profile", "@person")
        self.start_server()
        ipc = self.invoke(*AGENT, "profile", "73")
        self.assertEqual(ipc["data"], direct["data"])
        self.assertEqual(ipc["data"], {"id": "73", "name": "مینا", "username": "person",
                                      "type": "private", "is_verified": True})
        self.assertEqual(ipc["meta"]["transport"], "ipc")
        for value in ("+123****6789", "t.me/+PRIVATE", "0"):
            err = self.invoke(*AGENT, "profile", value, code=1)
            self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
        self.assertFalse((self.home / "writes").exists())

    def test_agent_identity_and_chat_do_not_serialize_raw_profiles(self):
        (self.home / "private-user").touch()
        self.start_server()
        for cmd, expected in [(("me",), 202), (("get-chat", "73"), 73)]:
            result = self.invoke(*AGENT, *cmd)
            self.assertEqual(result["data"]["id"], expected)
            self.assertNotIn("PRIVATE", str(result))

    def test_self_rights_are_separate_from_member_defaults(self):
        self.start_server()
        def rights(code=0):
            return self.invoke(*AGENT, "permissions", CHAT, code=code)
        admin = rights()["data"]
        self.assertEqual((admin["role"], admin["user_id"], admin["chat_id"]), ("administrator", "202", CHAT))
        self.assertTrue(admin["admin_rights"]["can_pin_messages"])
        self.assertFalse(admin["admin_rights"]["can_promote_members"])
        self.assertNotIn("PRIVATE", str(admin))
        self.assertNotIn("member_permissions", admin)
        (self.home / "restricted").touch()
        restricted = rights()["data"]
        self.assertNotIn("admin_rights", restricted)
        self.assertEqual(restricted["member_permissions"], {"can_send_messages": False})
        self.assertEqual(restricted["role"], "restricted")
        (self.home / "wrong-self").touch()
        self.assertEqual(rights(1)["error"]["code"], "TARGET_MISMATCH")
        (self.home / "not-member").touch()
        self.assertEqual(rights(1)["error"]["code"], "NOT_PARTICIPANT")
        self.assertFalse((self.home / "roster").exists())

    def test_roster_window_identity_and_privacy(self):
        self.start_server()
        args = (*AGENT, "members", CHAT, "--limit", "2")
        first = self.invoke(*args)
        self.assertEqual(first["data"], [{"id": "11", "name": "A", "role": "owner"},
                                        {"id": "12", "name": "B", "role": "administrator"}])
        self.assertTrue(first["meta"]["has_more"])
        self.assertEqual(first["meta"]["visibility"], "visible")
        self.assertNotIn("PRIVATE", str(first))
        self.assertEqual((self.home / "roster").read_text().strip(), "0 3")
        cursor = first["meta"]["next_cursor"]
        second = self.invoke(*args, "--cursor", cursor)
        self.assertEqual([row["id"] for row in second["data"]], ["13"])
        self.assertFalse(second["meta"]["has_more"])
        self.assertEqual((self.home / "roster").read_text().splitlines(), ["0 3", "1 4"])
        self.assertEqual(second["meta"]["scanned"], 2)
        (self.home / "reorder").touch()
        changed = self.invoke(*args, "--cursor", cursor, code=1)
        self.assertEqual(changed["error"]["code"], "INVALID_CURSOR")
        self.assertFalse((self.home / "writes").exists())

    def test_denied_hidden_empty_and_basic_group(self):
        self.start_server()
        def members(chat=CHAT, code=0):
            return self.invoke(*AGENT, "members", chat, code=code)
        denied = self.home / "deny-roster"
        denied.touch()
        for value in (CHAT, "-77"):
            result = members(value, 1)
            self.assertEqual(result["error"]["code"], "ACCESS_DENIED")
            self.assertIsNone(result["data"])
        self.assertFalse((self.home / "roster").exists())
        denied.unlink()
        self.assertEqual(members("-77")["data"], [{"id": "11", "name": "A", "role": "member"}])
        (self.home / "empty-roster").touch()
        empty = members()
        self.assertEqual(empty["data"], [])
        self.assertFalse(empty["meta"]["partial"])
        (self.home / "hidden-roster").touch()
        hidden = members()
        self.assertEqual(hidden["meta"]["visibility"], "limited")
        self.assertTrue(hidden["meta"]["partial"])
        self.assertIsNone(hidden["meta"]["has_more"])
        self.assertEqual(members("73", 1)["error"]["code"], "NOT_GROUP")

    def test_short_roster_cannot_prove_full_membership(self):
        (self.home / "short-roster").touch()
        data = self.invoke("--direct", *AGENT, "members", CHAT)
        self.assertTrue(data["meta"]["partial"])
        self.assertIsNone(data["meta"]["has_more"])
        self.assertEqual(data["meta"]["visibility"], "limited")