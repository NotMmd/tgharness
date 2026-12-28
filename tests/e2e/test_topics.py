"""Offline topic administration through the real CLI and IPC review path."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
CMD = (*ACC, "manage-topic", "@example")
CREATE = ("create", "--title", "گفتگو 🌱")


class Topics(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke(*ACC, "limits-set", "--read", "120", "--burst", "12", "--per-chat", "8")
        self.writes = self.home / "writes"

    def preview(self, *args):
        return self.invoke(*CMD, *args, "--dry-run")["data"]

    def execute(self, plan, *args, code=0):
        self.approve(plan["plan_id"])
        return self.invoke(*CMD, *args, "--execute", plan["plan_id"], code=code)

    def test_create_and_read_back(self):
        plan = self.preview(*CREATE)
        self.assertEqual(plan["effect"]["after"], {"title": CREATE[-1], "closed": False})
        self.assertIsNone(plan["effect"]["topic"])
        self.assertFalse(self.writes.exists())
        self.start_server()
        data = self.execute(plan, *CREATE)["data"]
        self.assertEqual((data["status"], data["topic"], data["chat_id"]), ("verified", 23, "-1001234567890"))
        self.assertEqual(self.invoke("receipt", plan["plan_id"])["data"]["topic"], 23)
        self.invoke(*CMD, *CREATE, "--execute", plan["plan_id"], code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["create"])

    def test_each_edit_has_its_own_approval(self):
        self.start_server()
        for action, extra, name, closed in (("rename", ("--title", "تازه"), "تازه", False),
                                             ("close", (), "تازه", True), ("reopen", (), "تازه", False)):
            args = (action, "--topic", "17", *extra)
            plan = self.preview(*args)
            self.assertEqual(plan["effect"]["after"], {"title": name, "closed": closed})
            self.assertNotIn("draft", str(plan))
            data = self.execute(plan, *args)["data"]
            self.assertEqual((data["action"], data["topic"], data["status"]), (action, 17, "verified"))
        self.assertEqual(self.writes.read_text().splitlines(), ["rename", "close", "reopen"])

    def test_general_and_invalid_combinations(self):
        self.start_server()
        for args in (("close",), ("close", "--topic", "1"), ("rename", "--title", "name", "--topic", "1"),
                     (*CREATE, "--topic", "17"), ("close", "--topic", "17", "--title", "name"),
                     ("create", "--title", "  "), ("create", "--title", "a" * 129),
                     ("rename", "--topic", "17"), ("create", "--title", "two\nlines")):
            error = self.invoke(*CMD, *args, "--dry-run", code=1)["error"]
            self.assertEqual(error["code"], "INVALID_ARGUMENT", args)
        self.assertFalse(self.writes.exists())

    def test_no_fallback(self):
        self.start_server()
        for flag, code in (("wrong-topic", "TARGET_MISMATCH"), ("foreign-forum", "TARGET_MISMATCH"),
                           ("short-topic", "TARGET_MISMATCH"), ("absent-row", "TARGET_MISMATCH"),
                           ("no-topics", "ACCESS_DENIED"), ("wrong-self", "ACCESS_DENIED"),
                           ("restricted", "ACCESS_DENIED")):
            marker = self.home / flag
            marker.touch()
            result = self.invoke(*CMD, "close", "--topic", "17", "--dry-run", code=1)
            self.assertEqual(result["error"]["code"], code, flag)
            marker.unlink()
        result = self.invoke(*ACC, "manage-topic", "-77", *CREATE, "--dry-run", code=1)
        self.assertEqual(result["error"]["code"], "NOT_FORUM")
        self.assertFalse(self.writes.exists())

    def test_stale_approval(self):
        self.start_server()
        args = ("close", "--topic", "17")
        for flag in ("no-topics", "changed-topic", "wrong-topic"):
            plan = self.preview(*args)
            marker = self.home / flag
            marker.touch()
            self.execute(plan, *args, code=1)
            marker.unlink()
            self.assertEqual(self.invoke("receipt", plan["plan_id"])["data"]["status"], "invalidated")
        plan = self.preview(*args)
        (self.home / "late-topic").touch()
        result = self.execute(plan, *args, code=1)
        self.assertEqual(result["data"]["status"], "not_applied")
        self.assertEqual(result["error"]["code"], "TOPIC_CHANGED")
        self.assertFalse(self.writes.exists())

    def test_ambiguous_create(self):
        self.start_server()
        for flag, status in (("no-map", "outcome_unknown"), ("wrong-map", "outcome_unknown"),
                             ("wrong-created-peer", "outcome_unknown"), ("topic-timeout", "outcome_unknown"),
                             ("wrong-created-title", "submitted_unverified")):
            marker = self.home / flag
            marker.touch()
            result = self.execute(self.preview(*CREATE), *CREATE, code=1)
            self.assertEqual(result["data"]["status"], status, flag)
            marker.unlink()
        self.assertEqual(self.writes.read_text().splitlines(), ["create"] * 5)

    def test_noop_and_ignored_edit(self):
        self.start_server()
        for args in (("reopen", "--topic", "17"), ("close", "--topic", "18"),
                     ("rename", "--topic", "17", "--title", "Topic")):
            result = self.invoke(*CMD, *args, "--dry-run", code=1)
            self.assertEqual(result["error"]["code"], "NO_CHANGE")
        args = ("reopen", "--topic", "18")
        (self.home / "ignore-topic").touch()
        result = self.execute(self.preview(*args), *args, code=1)
        self.assertEqual(result["data"]["status"], "submitted_unverified")
        self.assertEqual(self.writes.read_text().splitlines(), ["reopen"])

    def test_plan_cannot_move_or_change_action(self):
        self.start_server()
        rename = ("rename", "--topic", "17", "--title", "New")
        for changed in (("rename", "--topic", "18", "--title", "New"), ("close", "--topic", "17")):
            result = self.execute(self.preview(*rename), *changed, code=1)
            self.assertEqual(result["error"]["code"], "SCOPE_CHANGED")
        self.assertFalse(self.writes.exists())

    def test_owner_direct(self):
        (self.home / "forum-owner").touch()
        args = ("close", "--topic", "17")
        data = self.execute(self.preview(*args), *args)["data"]
        self.assertEqual(data["verification"], "forum_topic_readback")
        self.assertEqual(self.writes.read_text().splitlines(), ["close"])
