"""Saved Messages: verify self, including non-channel account-wide ID lookups."""
from .base import OfflineCase

ACC = ("--agent", "--account", "work")
SAVE = ("save-message", "-77", "81")


class Saved(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        self.invoke(*ACC, "limits-set", "--burst", "12", "--read", "120", "--per-chat", "8")
        self.writes = self.home / "writes"

    def test_page_search_and_ref(self):
        page = self.invoke(*ACC, "saved", "--limit", "1")
        self.assertEqual(page["data"][0]["ref"], "m1:202:202:91")
        self.start_server()
        cursor = page["meta"]["next_cursor"]
        second = self.invoke(*ACC, "saved", "--cursor", cursor)
        self.assertEqual([x["id"] for x in second["data"]], ["90"])
        found = self.invoke(*ACC, "saved", "طرح")["data"]
        self.assertEqual(found, second["data"])
        self.assertEqual(found, self.invoke(*ACC, "saved", "--ref", found[0]["ref"])["data"])
        self.assertEqual(found, self.invoke(*ACC, "saved", "--message-id", "90")["data"])
        self.assertEqual(self.invoke(*ACC, "saved", "طرح", "--cursor", cursor, code=1)["error"]["code"], "INVALID_CURSOR")
        self.assertFalse(self.writes.exists())

    def test_native_saved_completion(self):
        (self.home / "short-history").touch()
        for transport in ("direct", "ipc"):
            if transport == "ipc":
                self.start_server()
            for query in ("exact", "gap", "inexact"):
                result = self.invoke(*ACC, "saved", query)
                meta = result["meta"]
                self.assertEqual(meta["transport"], transport)
                self.assertEqual([row["id"] for row in result["data"]], ["24", "23", "22"])
                self.assertEqual(meta["partial"], query != "exact")
                self.assertIs(meta["has_more"], False if query == "exact" else None)

    def test_short_history_pages(self):
        (self.home / "short-history").touch()
        self.start_server()
        cursor = ()
        for start in range(24, 0, -5):
            result = self.invoke(*ACC, "--request-id", str(start), "saved", "--limit", "5", *cursor)
            meta = result["meta"]
            self.assertEqual(meta["transport"], "ipc")
            self.assertEqual(meta["request_id"], str(start))
            self.assertEqual([row["ref"] for row in result["data"]],
                             [f"m1:202:202:{i}" for i in range(start, max(start-5, 0), -1)])
            cursor = ("--cursor", meta["next_cursor"])
        self.assertFalse(meta["has_more"])
        self.assertIsNone(meta["next_cursor"])

    def test_requires_one_account(self):
        for flags in ((), ("--all-accounts",)):
            error = self.invoke("--agent", *flags, "saved", code=1)["error"]
            self.assertEqual(error["code"], "ACCOUNT_REQUIRED")
        row = self.invoke("--agent", "--account", "home", "saved", "--message-id", "90")["data"][0]
        self.assertEqual(row["ref"], "m1:101:101:90")
        self.invoke(*ACC, "saved", "--ref", row["ref"], code=1)
        for source in ("me", "self", "202"):
            error = self.invoke(*ACC, "save-message", source, "90", "--dry-run", code=1)["error"]
            self.assertEqual(error["code"], "INVALID_ARGUMENT")
        self.assertFalse(self.writes.exists())

    def test_wrong_account_or_chat(self):
        self.start_server()
        for ref in ("m1:101:101:90", "m1:202:-77:90", "m1:202:202:90:7"):
            self.invoke(*ACC, "saved", "--ref", ref, code=1)
        self.invoke(*ACC, "saved", "طرح", "--message-id", "90", code=1)
        for flag in ("other-self", "foreign-result"):
            marker = self.home / flag
            marker.touch()
            for args in ((), ("طرح",), ("--message-id", "90")):
                error = self.invoke(*ACC, "saved", *args, code=1)
                self.assertEqual(error["error"]["code"], "TARGET_MISMATCH")
                self.assertNotIn("PRIVATE_RESULT", str(error))
            marker.unlink()

    def test_verified_save(self):
        plan = self.invoke(*ACC, *SAVE, "--dry-run")["data"]
        self.assertEqual(plan["effect"]["chat_id"], "202")
        self.assertEqual(plan["effect"]["from_chat_id"], "-77")
        self.assertFalse(self.writes.exists())
        self.start_server()
        key = plan["plan_id"]
        self.approve(key)
        data = self.invoke(*ACC, *SAVE, "--execute", key)["data"]
        self.assertEqual(data["status"], "verified")
        self.assertEqual(data["ref"], "m1:202:202:91")
        self.assertEqual(self.invoke("receipt", key)["data"]["ref"], data["ref"])
        self.invoke(*ACC, *SAVE, "--execute", key, code=1)
        self.assertEqual(self.writes.read_text().splitlines(), ["save"])

    def test_recheck(self):
        self.start_server()
        for flag in ("changed", "protected-message", "other-self", "wrong-source"):
            key = self.invoke(*ACC, *SAVE, "--dry-run")["data"]["plan_id"]
            self.approve(key)
            marker = self.home / flag
            marker.touch()
            self.invoke(*ACC, *SAVE, "--execute", key, code=1)
            marker.unlink()
        self.assertFalse(self.writes.exists())

    def test_wrong_saved_origin(self):
        self.start_server()
        key = self.invoke(*ACC, *SAVE, "--dry-run")["data"]["plan_id"]
        self.approve(key)
        (self.home / "wrong-origin").touch()
        data = self.invoke(*ACC, *SAVE, "--execute", key, code=1)["data"]
        self.assertEqual(data["status"], "submitted_unverified")
        self.assertNotIn("ref", data)
