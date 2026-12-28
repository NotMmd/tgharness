import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tgharness import cli
from tgharness.core.config import Config
from tgharness.core.errors import HarnessError


class LoginSelection(unittest.IsolatedAsyncioTestCase):
    def patched(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test.yaml"
        self.path.write_text("telegram: {default_account: home, accounts: {home: {}, work: {}}}")
        self.cfg = Config(self.path)
        self.cfg.ipc_socket = self.path.parent / "isolated.sock"
        self.parser = cli.build_parser()
        self.dispatch = self.patched(patch.object(cli, "_dispatch_with_transport", side_effect=AssertionError))
        self.patched(patch.object(cli, "config", self.cfg))
        self.patched(patch.object(cli, "Config", return_value=self.cfg))
        for stream in (cli.sys.stdin, cli.sys.stdout):
            self.patched(patch.object(stream, "isatty", return_value=True))
        self.login = self.patched(patch.object(cli, "login_interactive"))
        self.setup = self.patched(patch.object(cli, "setup_interactive", return_value=self.cfg))

    async def run_args(self, *args):
        return await cli._run(self.parser.parse_args(args))

    async def test_ambiguous_or_conflicting_selection_never_prompts(self):
        for args in ("login", "account login", "setup", "--account home login --account work",
                     "--all-accounts login", "--account home account login work", "--accounts home,work setup",
                     "--account home account add new --login"):
            with self.subTest(args=args):
                with self.assertRaises(HarnessError) as raised:
                    await self.run_args(*args.split())
                self.assertEqual(raised.exception.code, "ACCOUNT_REQUIRED")
        self.dispatch.assert_not_awaited()
        self.setup.assert_not_called()
        self.login.assert_not_awaited()

    async def test_global_login_alias_is_not_ignored(self):
        await self.run_args("--account", "work", "account", "login")
        self.assertEqual(self.login.await_args.kwargs["account"], "work")
        await self.run_args("setup", "--no-login")
        self.login.assert_awaited_once()

    async def test_busy_owner_prevents_interactive_login(self):
        import socket
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(str(self.cfg.ipc_socket))
            self.cfg.ipc_socket.chmod(0o600)
            with self.assertRaises(HarnessError) as raised:
                await self.run_args("account", "login", "work")
            self.assertEqual(raised.exception.code, "SESSION_BUSY")
            self.login.assert_not_awaited()
