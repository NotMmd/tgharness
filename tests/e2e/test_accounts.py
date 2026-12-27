from .base import OfflineCase


class AccountTests(OfflineCase):
    def test_failed_account_is_isolated_and_redacted(self):
        self.configure()
        (self.home / "locked-office").touch()
        response = self.invoke("--accounts", "work,home", "me", code=1)
        self.assertEqual(response["error"]["code"], "BATCH_FAILED")
        work, home = response["data"]["results"]
        self.assertEqual(work["account"], "work")
        self.assertEqual(work["error"]["code"], "SESSION_BUSY")
        self.assertEqual(home["data"]["id"], 101)
        self.assertNotIn("PRIVATE_LOCK_DETAIL", str(response))
        self.start_server(work_error="SESSION_BUSY")
        status = self.invoke("account", "list")
        self.assertNotIn("PRIVATE_LOCK_DETAIL", str(status))
        self.assertEqual(self.invoke("--account", "home", "me")["data"]["id"], 101)
