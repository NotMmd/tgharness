from contextlib import redirect_stdout
from io import StringIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import unittest

from tgharness.core import auth
from tgharness.core.errors import public_error
from .base import OfflineCase


class ClosedInputTests(OfflineCase):
    def test_setup_has_no_secret_argument(self):
        from tgharness.cli import build_parser
        args = build_parser().parse_args(["setup"])
        self.assertFalse(hasattr(args, "api_hash"))

    def test_no_prompts_or_partial_registration(self):
        self.configure()
        before = self.config.read_bytes()
        for args in [("account", "login", "work"), ("login",), ("setup",),
                     ("account", "add", "extra", "--login")]:
            err = self.invoke("--json", *args, code=1)["error"]
            self.assertEqual(err["code"], "LOCAL_TERMINAL_REQUIRED")
            self.assertIn("local", err["next_action"])
            self.assertNotIn("synthetic", str(err))
        self.assertEqual(self.config.read_bytes(), before)
        self.assertFalse((self.home / "sessions").exists())


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def test_reuse_and_cancel(self):
        app = AsyncMock()
        app.get_me.return_value = SimpleNamespace(id=101)
        cfg = unittest.mock.Mock()
        cfg.account.return_value.name = "home"
        with patch.object(auth, "get_client", return_value=app), \
             patch.object(auth.sys, "stdin", SimpleNamespace(isatty=lambda: True)), \
             patch.object(auth, "_prompt", side_effect=EOFError), redirect_stdout(StringIO()):
            app.connect.return_value = True
            self.assertEqual((await auth.login_interactive(cfg=cfg)).id, 101)
            app.send_code.assert_not_awaited()
            app.connect.return_value = False
            with self.assertRaises(Exception) as exc:
                await auth.login_interactive(cfg=cfg)
            self.assertEqual(public_error(exc.exception, "login")["code"], "LOGIN_CANCELLED")
        self.assertEqual(app.disconnect.await_count, 2)

    def test_structured_failures(self):
        for kind, code in [("SessionRevoked", "AUTH_REQUIRED"), ("PhoneCodeExpired", "CODE_EXPIRED"),
                           ("UserDeactivated", "ACCOUNT_DEACTIVATED"), ("PasswordHashInvalid", "INVALID_2FA"),
                           ("PhoneCodeInvalid", "INVALID_CODE")]:
            exc = type(kind, (Exception,), {})("confidential")
            err = public_error(exc, "login")
            self.assertEqual(err["code"], code)
            self.assertNotIn("confidential", str(err))
