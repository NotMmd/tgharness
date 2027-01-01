from .base import OfflineCase


class ThreadTests(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_topic_scope_and_pagination(self):
        self.start_server()
        result = self.invoke("topics", "@example", "--query", "پروژه")
        self.assertEqual(result["data"][0]["topic_id"], "7")
        self.assertEqual(result["data"][0]["unread"], 2)
        page = self.invoke("thread", "@example", "7", "--limit", "1")
        self.assertEqual(page["meta"]["topic"]["name"], "پروژه")
        self.assertEqual(page["data"][0]["id"], "44")
        self.assertTrue(page["meta"]["has_more"])
        last = self.invoke("thread", "@example", "7", "--cursor", page["meta"]["next_cursor"])
        self.assertEqual([m["id"] for m in last["data"]], ["43"])
        self.assertTrue(last["meta"]["partial"])
        self.assertEqual(self.invoke("thread", "@example", "8", code=1)["error"]["code"], "TOPIC_UNAVAILABLE")

    def test_other_topic_does_not_consume_lookahead(self):
        (self.home / "sparse-page").touch()
        args = ("thread", "@example", "7", "--limit", "2")
        first = self.invoke(*args)
        self.assertTrue(first["meta"]["partial"])
        cursor = first["meta"]["next_cursor"]
        self.assertTrue(cursor, first)
        self.start_server()
        last = self.invoke(*args, "--cursor", cursor)
        self.assertEqual([m["id"] for m in first["data"] + last["data"]], ["44", "43", "40", "39"])
        self.assertIsNone(last["meta"]["next_cursor"])

    def test_empty_discussion(self):
        for args in [("replies", "@channel", "67"), ("context", "https://t.me/channel/67?comment=12")]:
            self.assertEqual(self.invoke(*args, code=1)["error"]["code"], "NO_DISCUSSION")

    def test_channel_vs_group_replies(self):
        post = self.invoke("replies", "@channel", "66")
        self.assertEqual(post["meta"]["source"]["message_id"], "66")
        self.assertEqual(post["meta"]["root"], {"message_id": "42", "chat_id": "-1001234567890"})
        self.assertNotEqual(post["meta"]["source"]["chat_id"], post["meta"]["root"]["chat_id"])
        group = self.invoke("replies", "@example", "42")
        self.assertEqual(group["meta"]["source"], group["meta"]["root"])
        self.assertEqual([m["reply_to"] for m in group["data"]], ["43", "42"])

    def test_probe_does_not_assert_deletion(self):
        data = self.invoke("probe-message", "@example", "42")["data"]
        self.assertTrue(data["exists"])
        self.assertEqual(data["message_id"], "42")
        empty = self.invoke("probe-message", "@example", "40")["data"]
        self.assertEqual(empty["status"], "unavailable")
        self.assertIsNone(empty["exists"])
        self.assertTrue(empty["empty"])
        mismatch = self.invoke("probe-message", "@example", "51", code=1)
        self.assertEqual(mismatch["error"]["code"], "TARGET_MISMATCH")
