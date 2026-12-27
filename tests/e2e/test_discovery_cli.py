import subprocess

from .base import OfflineCase, TIMEOUT


class DiscoveryCLI(OfflineCase):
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
        self.assertFalse({"python", "call", "approve", "raw", "account login", "download"} & set(names))
        self.assertNotIn("PRIVATE_BROKEN", str(result))
        self.assertNotIn("input_schema", str(result))
        filtered = self.invoke("--json", "commands", "search", "--effect", "read")
        self.assertTrue({"search", "search-global"} <= {s["name"] for s in filtered["data"]})
        writes = self.invoke("commands", "--effect", "reviewed_write")["data"]
        self.assertEqual([x["name"] for x in writes], ["send", "upload"])
        self.assertFalse(list(self.home.rglob("*.session*")))
