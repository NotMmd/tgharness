import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram.errors import SessionPasswordNeeded

from tgharness.core import auth
from tgharness.core.errors import HarnessError


class AuthGuardTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.yaml"
        self.data = Path(directory.name) / "data"
        self.tty = SimpleNamespace(isatty=lambda: True)

    async def test_no_terminal_stops_before_config_prompt_or_client(self):
        closed = StringIO()
        closed.close()
        for stream in (StringIO(), None, closed):
            with self.subTest(stream=stream), patch.object(auth.sys, "stdin", stream), \
                 patch.object(auth, "Config") as config, patch.object(auth, "get_client") as client, \
                 patch.object(auth, "_prompt") as prompt, patch.object(auth.getpass, "getpass") as secret, \
                 patch.object(auth, "write_config") as write, redirect_stdout(StringIO()) as output:
                with self.assertRaises(HarnessError) as setup:
                    auth.setup_interactive(api_id=1, api_hash="synthetic", workdir=self.data, config_path=self.path)
                with self.assertRaises(HarnessError) as login:
                    await auth.login_interactive()
                self.assertEqual(setup.exception.code, "LOCAL_TERMINAL_REQUIRED")
                self.assertEqual(login.exception.code, "LOCAL_TERMINAL_REQUIRED")
                for call in (config, client, prompt, secret, write):
                    call.assert_not_called()
                self.assertEqual(output.getvalue(), "")

    async def test_multiple_accounts_require_an_explicit_login_even_with_one_enabled(self):
        self.path.write_text("telegram: {default_account: home, accounts: {home: {}, work: {enabled: false}}}")
        cfg = auth.Config(self.path)
        app = AsyncMock()
        app.connect.return_value = True
        app.get_me.return_value = SimpleNamespace(id=11, is_bot=False)
        with patch.object(auth.sys, "stdin", self.tty), patch.object(auth, "get_client", return_value=app) as client, \
             redirect_stdout(StringIO()) as output:
            for alias in (None, "", "  "):
                with self.subTest(alias=alias):
                    with self.assertRaises(HarnessError) as caught:
                        await auth.login_interactive(cfg=cfg, account=alias)
                    self.assertEqual(caught.exception.code, "ACCOUNT_REQUIRED")
            client.assert_not_called()
            self.assertEqual(output.getvalue(), "")
            user = await auth.login_interactive(cfg=cfg, account="work")
            client.assert_called_once_with(cfg=cfg, account="work", allow_disabled=True)
            self.assertEqual(user.id, 11)
            app.disconnect.assert_awaited_once()

    async def test_sender_kind_login_bot_never_prompts_for_phone(self):
        self.path.write_text("telegram: {accounts: {service: {kind: bot, expected_id: 202}}}")
        cfg = auth.Config(self.path)
        app = AsyncMock()
        app.connect.return_value = False
        app.sign_in_bot.return_value = SimpleNamespace(id=202, is_bot=True)
        with patch.object(auth.sys, "stdin", self.tty), patch.object(auth, "get_client", return_value=app), \
             patch.object(auth.getpass, "getpass", return_value="202:synthetic"), \
             patch.object(auth, "_prompt", side_effect=AssertionError), redirect_stdout(StringIO()) as out:
            self.assertEqual((await auth.login_interactive(cfg=cfg, account="service")).id, 202)
            app.send_code.assert_not_awaited()
            app.sign_in_bot.assert_awaited_once_with("202:synthetic")
            self.assertNotIn("synthetic", self.path.read_text() + out.getvalue())

    async def test_bot_api_login_pins_id_before_storing(self):
        self.path.write_text('telegram: {accounts: {service: {kind: bot, protocol: botapi, expected_id: 202}}}')
        cfg = auth.Config(self.path)
        cfg.workdir = self.data
        target = self.data / 'service.bot-token'
        with patch.object(auth.sys, 'stdin', self.tty), redirect_stdout(StringIO()) as out, \
             patch.object(auth, '_secret', side_effect=['203:synthetic', '202:synthetic', '202:synthetic']), \
             patch('http.client.HTTPSConnection') as https:
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true,"result":{"id":203,"is_bot":true}}'
            for calls in (0, 1):
                with self.assertRaises(HarnessError) as err:
                    await auth.login_interactive(cfg=cfg)
                self.assertEqual(err.exception.code, 'SENDER_MISMATCH')
                self.assertEqual(https.call_count, calls)
                self.assertFalse(target.exists())
            response.read.return_value = b'{"ok":true,"result":{"id":202,"is_bot":true}}'
            self.assertEqual((await auth.login_interactive(cfg=cfg)).id, 202)
        self.assertEqual(target.stat().st_mode & 0o777, 0o600)
        self.assertNotIn('synthetic', self.path.read_text() + out.getvalue())

    async def test_bot_api_proxy_and_no_redirect(self):
        self.path.write_text('telegram: {accounts: {service: {kind: bot, protocol: botapi, expected_id: 202, '
                             'proxy: "http://127.0.0.1:8888"}}}')
        cfg = auth.Config(self.path)
        with patch.object(auth.sys, 'stdin', self.tty), redirect_stdout(StringIO()), \
             patch.object(auth, '_secret', return_value='202:synthetic'), \
             patch('http.client.HTTPSConnection') as https:
            response = https.return_value.getresponse.return_value
            response.status = 307
            response.read.return_value = b'{"ok":true,"result":{"id":202,"is_bot":true}}'
            with self.assertRaises(HarnessError) as err:
                await auth.login_interactive(cfg=cfg)
            self.assertEqual(err.exception.code, 'BOT_API_REJECTED')
            https.assert_called_once_with('127.0.0.1', port=8888, timeout=10)
            https.return_value.set_tunnel.assert_called_once_with('api.telegram.org', 443)
            https.return_value.request.assert_called_once()
            self.assertNotIn('synthetic', str(err.exception))
        with self.assertRaises(ValueError):
            cfg.add_account('other', kind='bot', protocol='botapi', expected_id=202,
                            proxy_endpoint='socks5://localhost:1080')

    def test_bot_api_setup_without_app_credentials(self):
        with patch.object(auth.sys, 'stdin', self.tty), redirect_stdout(StringIO()) as out, \
             patch('builtins.input', side_effect=['bot', 'botapi', '202', '']), \
             patch.object(auth, '_secret', side_effect=AssertionError):
            cfg = auth.setup_interactive(config_path=self.path, workdir=self.data)
        self.assertIn('MTProto (recommended)', out.getvalue())
        self.assertIn('Bot API', out.getvalue())
        self.assertFalse(cfg.api_id or cfg.api_hash)
        self.assertEqual(cfg.account().routing()['protocol'], 'botapi')
        cfg.validate()
        self.assertEqual(cfg.account().expected_id, 202)
        with self.assertRaises(ValueError):
            cfg.add_account('personal', kind='user', protocol='botapi')
        with self.assertRaises(ValueError):
            cfg.add_account('invalid', kind='bot', expected_id=202, protocol='hybrid')
        cfg.add_account('alternate', kind='bot', expected_id=202)
        self.assertEqual(cfg.account('alternate').routing()['protocol'], 'mtproto')
        with self.assertRaises(RuntimeError):
            cfg.validate()
        self.assertEqual(cfg.account('default').routing()['protocol'], 'botapi')

    def test_sender_kind_first_run_and_proxy(self):
        with patch.object(auth.sys, "stdin", self.tty), redirect_stdout(StringIO()), \
             patch('builtins.input', side_effect=['bot', '', '202', 'http://127.0.0.1:8888']):
            cfg = auth.setup_interactive(api_id=1, api_hash='synthetic', config_path=self.path, workdir=self.data)
        acct = cfg.account()
        self.assertEqual((acct.kind, acct.expected_id), ('bot', 202))
        self.assertEqual(acct.proxy, dict(scheme='http', hostname='127.0.0.1', port=8888))
        self.assertFalse(acct.bot_token)
        self.assertNotIn('127.0.0.1', str(acct.public_dict()))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_sender_kind_proxy_rejects_credentials_and_invalid_endpoints(self):
        for url in ('http://a:b@host:80', 'https://example:443/', 'socks5://example', 'http://host:1/path'):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.path.write_text(f'telegram: {{proxy: "{url}"}}')
                auth.Config(self.path).account()

    def test_sender_kind_no_shared_bot_secret(self):
        self.path.write_text("telegram: {bot_token: '202:synthetic', accounts: {home: {}, work: {}}}")
        cfg = auth.Config(self.path)
        self.assertIsNone(cfg.account('home').bot_token)
        self.assertIsNone(cfg.account('work').bot_token)

    def test_write_config_refuses_ambiguous_or_invalid_defaults_without_writes(self):
        for settings, code in (
            ("accounts: {home: {}, work: {}}", "ACCOUNT_REQUIRED"),
            ("accounts: {home: {}, work: {}}, default_account: unknown", "INVALID_CONFIG"),
            ("accounts: {home: {}}, default_account: unknown", "INVALID_CONFIG"),
            ("accounts: {home: {}}, default_account: []", "INVALID_CONFIG"),
            ("accounts: {home: {}}, default_account: ''", "INVALID_CONFIG"),
            ("default_account: 'invalid alias'", "INVALID_CONFIG"),
            ("accounts: [home, work]", "INVALID_CONFIG"),
        ):
            with self.subTest(settings=settings):
                original = f"telegram: {{{settings}}}"
                self.path.write_text(original)
                with self.assertRaises(HarnessError) as caught:
                    auth.write_config(api_id=1, api_hash="synthetic", config_path=self.path, workdir=self.data)
                self.assertEqual(caught.exception.code, code)
                self.assertEqual(self.path.read_text(), original)
                self.assertFalse(self.data.exists())

    def test_setup_keeps_single_account_or_valid_multi_account_default(self):
        for settings, expected in (
            ("session_name: legacy", "default"),
            ("accounts: {home: {session_name: legacy}}", "home"),
            ("accounts: {home: {}, work: {session_name: legacy}}, default_account: work", "work"),
        ):
            with self.subTest(settings=settings), patch.object(auth.sys, "stdin", self.tty), redirect_stdout(StringIO()):
                self.path.write_text(f"telegram: {{{settings}}}")
                cfg = auth.setup_interactive(api_id=1, api_hash="synthetic", config_path=self.path, workdir=self.data)
                self.assertEqual(cfg.default_account, expected)
                self.assertEqual(cfg.session_name, "legacy")
                self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_write_config_does_not_ignore_unknown_requested_default(self):
        for original, requested in (("telegram: {accounts: {home: {}}}", "unknown"),
                                    ("telegram: {default_account: home}", "bad alias")):
            with self.subTest(requested=requested):
                self.path.write_text(original)
                with self.assertRaises(HarnessError) as caught:
                    auth.write_config(api_id=1, api_hash="synthetic", config_path=self.path, workdir=self.data,
                                      default_account=requested)
                self.assertEqual(caught.exception.code, "INVALID_CONFIG")
                self.assertEqual(self.path.read_text(), original)

    async def test_login_needs_a_positive_integer_identity_before_reporting_success(self):
        self.path.write_text("telegram: {session_name: legacy}")
        cfg = auth.Config(self.path)
        for method in ("get_me", "sign_in", "check_password"):
            app = AsyncMock()
            app.connect.return_value = method == "get_me"
            app.send_code.return_value = SimpleNamespace(phone_code_hash="stub")
            if method == "check_password":
                app.sign_in.side_effect = SessionPasswordNeeded()
            for user_id in (None, False, True, 0, -1, 2.5, "42", 42):
                with self.subTest(method=method, user_id=user_id):
                    app.reset_mock()
                    user = SimpleNamespace(id=user_id, is_bot=False) if user_id is not None else None
                    getattr(app, method).return_value = user
                    with patch.object(auth.sys, "stdin", self.tty), patch.object(auth, "get_client", return_value=app), \
                         patch.object(auth.getpass, "getpass", return_value="stub"), redirect_stdout(StringIO()) as out:
                        if user_id == 42:
                            self.assertIs(await auth.login_interactive(cfg=cfg, phone="stub"), user)
                            self.assertIn("logged in as", out.getvalue().lower())
                        else:
                            with self.assertRaises(HarnessError) as caught:
                                await auth.login_interactive(cfg=cfg, phone="stub")
                            self.assertEqual(caught.exception.code, "IDENTITY_UNAVAILABLE")
                            self.assertNotIn("logged in", out.getvalue().lower())
                    app.disconnect.assert_awaited_once()
