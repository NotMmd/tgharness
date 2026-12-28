"""Custom Telegram folders, distinct from main/archive lists."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
CMD = (*ACC, "manage-folder")


class Folders(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.writes = self.home / "writes"

    def test_read_and_filter(self):
        rows = self.invoke(*ACC, "folders")["data"]
        self.assertEqual([x["folder_id"] for x in rows], [2, 6])
        self.assertTrue(rows[1]["shared"])
        self.assertNotIn("include", rows[0])
        self.start_server()
        picked = self.invoke(*ACC, "--view", "detail", "folders", "--query", "work")
        self.assertEqual(picked["meta"]["transport"], "ipc")
        row, = picked["data"]
        self.assertEqual(row["pinned"], ["-77"])
        self.assertEqual(row["include"], ["-1001234567890"])
        self.assertEqual(row["exclude"], ["73"])
        self.assertEqual(row["rules"], ["groups", "exclude_read"])
        self.assertNotIn("access_hash", str(row))
        self.assertEqual(self.invoke(*ACC, "folders", "--folder-id", "6")["data"], rows[1:])
        self.assertFalse(self.writes.exists())

    def preview(self, *args):
        return self.invoke(*CMD, *args, "--dry-run")["data"]

    def execute(self, plan, *args, code=0):
        self.approve(plan["plan_id"])
        return self.invoke(*CMD, *args, "--execute", plan["plan_id"], code=code)

    def test_create_then_delete_only_filter(self):
        create = ("create", "--title", "مطالعه", "--peer-id", "73")
        plan = self.preview(*create)
        self.assertIsNone(plan["effect"]["before"])
        self.assertEqual(plan["effect"]["after"]["include"], ["73"])
        self.assertFalse(self.writes.exists())
        self.start_server()
        data = self.execute(plan, *create)["data"]
        self.assertEqual((data["status"], data["folder_id"], data["sender_id"]), ("verified", 3, "202"))
        delete = ("delete", "--folder-id", "3")
        plan = self.preview(*delete)
        self.assertIsNone(plan["effect"]["after"])
        self.assertEqual(plan["effect"]["before"]["title"], "مطالعه")
        self.assertEqual(self.execute(plan, *delete)["data"]["status"], "verified")
        self.assertEqual(self.invoke("receipt", plan["plan_id"])["data"]["folder_id"], 3)
        self.assertEqual(self.invoke(*ACC, "folders", "--folder-id", "3")["data"], [])
        self.assertEqual(self.writes.read_text().splitlines(), ["update:3", "delete:3"])

    def test_membership_preserves_rules_and_title(self):
        # Two previews and two executions may now fit in a single second.
        self.invoke(*ACC, "limits-set", "--burst", "4")
        self.start_server()
        add = ("add", "--folder-id", "2", "--peer-id", "73")
        plan = self.preview(*add)
        before, after = (plan["effect"][k] for k in ("before", "after"))
        self.assertEqual(after, dict(before, include=before["include"] + ["73"], exclude=[], explicit_count=3))
        self.assertEqual(self.execute(plan, *add)["data"]["status"], "verified")
        remove = ("remove", "--folder-id", "2", "--peer-id", "-77")
        plan = self.preview(*remove)
        self.assertEqual(plan["effect"]["after"]["pinned"], [])
        self.assertEqual(plan["effect"]["after"]["exclude"], ["-77"])
        self.assertEqual(self.execute(plan, *remove)["data"]["status"], "verified")
        self.assertEqual(self.writes.read_text().splitlines(), ["update:2"] * 2)

    def test_reject_shared_default_invalid_and_noop(self):
        self.start_server()
        for args, code in [(("delete", "--folder-id", "6"), "ACCESS_DENIED"),
                           (("delete", "--folder-id", "1"), "INVALID_ARGUMENT"),
                           (("delete", "--folder-id", "2", "--peer-id", "73"), "INVALID_ARGUMENT"),
                           (("create", "--title", "🌱" * 7, "--peer-id", "73"), "INVALID_ARGUMENT"),
                           (("add", "--folder-id", "2", "--peer-id", "-77"), "NO_CHANGE"),
                           (("remove", "--folder-id", "2", "--peer-id", "73"), "NO_CHANGE")]:
            self.assertEqual(self.invoke(*CMD, *args, "--dry-run", code=1)["error"]["code"], code)
        self.assertFalse(self.writes.exists())

    def test_entity_only_change_invalidates_approval(self):
        self.start_server()
        args = ("delete", "--folder-id", "2")
        plan = self.preview(*args)
        (self.home / "folder-entity").touch()
        result = self.execute(plan, *args, code=1)
        self.assertEqual(result["error"]["code"], "SCOPE_CHANGED")
        self.assertEqual(self.invoke("receipt", plan["plan_id"])["data"]["status"], "invalidated")
        self.assertFalse(self.writes.exists())

    def test_change_after_claim(self):
        self.start_server()
        args = ("delete", "--folder-id", "2")
        plan = self.preview(*args)
        (self.home / "race-folder").touch()
        result = self.execute(plan, *args, code=1)
        self.assertEqual(result["error"]["code"], "FOLDER_CHANGED")
        self.assertEqual(result["data"]["status"], "not_applied")
        self.assertFalse(self.writes.exists())

    def test_ignored_delete_never_retries(self):
        args = ("delete", "--folder-id", "2")
        plan = self.preview(*args)
        (self.home / "ignore-folder").touch()
        result = self.execute(plan, *args, code=1)
        self.assertEqual(result["data"]["status"], "submitted_unverified")
        self.invoke(*CMD, *args, "--execute", plan["plan_id"], code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["delete:2"])

    def test_account_and_static_last_chat(self):
        self.assertEqual(self.invoke("--agent", "folders", code=1)["error"]["code"], "ACCOUNT_REQUIRED")
        self.assertEqual(self.invoke("--all-accounts", "folders", code=1)["error"]["code"], "ACCOUNT_REQUIRED")
        self.start_server()
        create = ("create", "--title", "Study", "--peer-id", "73")
        self.execute(self.preview(*create), *create)
        result = self.invoke(*CMD, "remove", "--folder-id", "3", "--peer-id", "73", "--dry-run", code=1)
        self.assertEqual(result["error"]["code"], "EMPTY_FOLDER")
        self.assertEqual(self.writes.read_text().splitlines(), ["update:3"])
