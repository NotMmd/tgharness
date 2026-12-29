import asyncio
import time
import unittest
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pyrogram import raw
from pyrogram.raw.core import TLObject
from pyrogram.errors import SessionPasswordNeeded
from tgharness.core import auth, qr_login
from tgharness.core.config import AccountConfig
from tgharness.core.errors import HarnessError


def success(uid):
    user = raw.types.User(id=uid, first_name='Sample')
    result = raw.types.auth.LoginTokenSuccess(authorization=raw.types.auth.Authorization(user=user))
    return TLObject.read(BytesIO(result.write()))


class LoginQR(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.account = AccountConfig('work', 'work', True, None, None, None, False, True, 10, 'user', 202)
        self.original = AsyncMock()
        self.app = SimpleNamespace(api_id=1, api_hash='synthetic', no_updates=True, handle_updates=self.original,
                                   storage=AsyncMock(), session=AsyncMock(), invoke=AsyncMock(),
                                   connect=AsyncMock(return_value=False), disconnect=AsyncMock())

    async def test_qr_login_dc_migration(self):
        app = self.app
        app.storage.test_mode.return_value = False
        app.invoke.side_effect = [raw.types.auth.LoginTokenMigrateTo(dc_id=3, token=b'synthetic'), success(202)]
        with patch('pyrogram.session.Auth') as factory, patch('pyrogram.session.Session') as session:
            factory.return_value.create = AsyncMock(return_value=b'fixture')
            session.return_value = AsyncMock()
            original = app.session
            user = await qr_login.authorize(app, self.account)
            self.assertEqual(user.id, 202)
            original.stop.assert_awaited_once()
            app.storage.dc_id.assert_awaited_once_with(3)
            session.return_value.start.assert_awaited_once()
            query = app.invoke.await_args.args[0]
            self.assertIsInstance(query, raw.functions.auth.ImportLoginToken)
            self.assertEqual(query.token, b'synthetic')
            app.storage.user_id.assert_awaited_once_with(202)
            app.storage.is_bot.assert_awaited_once_with(False)
        self.assertIs(app.handle_updates, self.original)
        self.assertTrue(app.no_updates)

    async def test_qr_login_rejects_other_user_before_storage(self):
        self.app.invoke.return_value = success(303)
        with self.assertRaises(HarnessError) as caught:
            await qr_login.authorize(self.app, self.account)
        self.assertEqual(caught.exception.code, 'SENDER_MISMATCH')
        self.app.storage.user_id.assert_not_awaited()
        self.assertIs(self.app.handle_updates, self.original)

    async def test_qr_login_bounded_expiry(self):
        self.app.invoke.return_value = raw.types.auth.LoginToken(expires=10, token=b'no')
        with patch.object(qr_login, 'screen') as screen, self.assertRaises(HarnessError) as caught:
            await qr_login.authorize(self.app, self.account)
        self.assertEqual(caught.exception.code, 'QR_EXPIRED')
        screen.assert_not_called()
        self.assertLessEqual(self.app.invoke.await_count, 4)
        self.app.storage.user_id.assert_not_awaited()

    async def test_qr_login_cancel_restores_handler(self):
        self.app.invoke.return_value = raw.types.auth.LoginToken(expires=int(time.time())+30, token=b'no')
        started = asyncio.Event()
        def shown(*args):
            started.set()
            return nullcontext()
        with patch.object(qr_login, 'screen', shown):
            task = asyncio.create_task(qr_login.authorize(self.app, self.account))
            await asyncio.wait_for(started.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertTrue(self.app.no_updates)
        self.assertIs(self.app.handle_updates, self.original)

    def test_qr_login_renderer_passes_input_privately(self):
        with patch.object(qr_login.shutil, 'which', return_value='/usr/bin/qrencode'), \
             patch.object(qr_login.subprocess, 'run') as run:
            run.return_value = SimpleNamespace(returncode=0, stdout=b'BAD')
            with self.assertRaises(HarnessError) as error:
                qr_login.render(b'unit-input')
            self.assertEqual(error.exception.code, 'QR_UNAVAILABLE')
            self.assertNotIn('tg://', repr(run.call_args.args))
            self.assertEqual(run.call_args.kwargs['input'], b'tg://login?token=dW5pdC1pbnB1dA')
            self.assertNotIn('tg://', str(error.exception))

    async def test_qr_login_rejects_bot_before_connection(self):
        from dataclasses import replace
        bot = replace(self.account, kind='bot')
        cfg = SimpleNamespace(account=lambda *a, **kw: bot, accounts={'work': {}})
        tty = SimpleNamespace(isatty=lambda: True)
        with patch.object(auth.sys, 'stdin', tty), patch.object(auth.sys.stdout, 'isatty', return_value=True), \
             patch.object(auth, 'get_client') as client, self.assertRaises(HarnessError) as error:
            await auth.login_interactive(cfg=cfg, account='work', qr=True)
        self.assertEqual(error.exception.code, 'INVALID_ARGUMENT')
        client.assert_not_called()

    async def test_qr_login_two_factor(self):
        cfg = SimpleNamespace(account=lambda *a, **kw: self.account, accounts={'work': {}})
        self.app.invoke.side_effect = SessionPasswordNeeded()
        self.app.check_password = AsyncMock(return_value=SimpleNamespace(id=202, is_bot=False))
        tty = SimpleNamespace(isatty=lambda: True)
        with patch.object(auth.sys, 'stdin', tty), patch.object(auth.sys.stdout, 'isatty', return_value=True), \
             patch.object(auth, 'get_client', return_value=self.app), patch('builtins.print'), \
             patch.object(auth.getpass, 'getpass', return_value='synthetic'):
            self.assertEqual((await auth.login_interactive(cfg=cfg, account='work', qr=True)).id, 202)
        self.app.check_password.assert_awaited_once_with('synthetic')
        self.app.disconnect.assert_awaited_once()
