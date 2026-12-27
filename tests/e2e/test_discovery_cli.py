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
