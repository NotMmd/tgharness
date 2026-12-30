from .base import OfflineCase


class BotAPI(OfflineCase):
    selected = ('--agent', '--account', 'service')
    send = (*selected, 'send', '-1001234567890', 'سلام', '--silent')

    def setUp(self):
        super().setUp()
        self.config.write_text('harness: {pretty_json: false}\ntelegram: {accounts: {service: {kind: bot, protocol: botapi, expected_id: 202}}}')
        self.token = self.home / 'sessions/service.bot-token'
        self.token.parent.mkdir()
        self.token.write_text('202:synthetic')
        self.token.chmod(0o600)
        self.trace = self.home / 'http_calls'
        (self.home / 'fake-http').touch()

    def test_full_access_bot_api(self):
        self.token.unlink()
        self.config.write_text("{}")
        helper = self.home / 'login-helper'
        helper.write_text('#!/bin/sh\n[ "$2" = bot_token ] && printf 202:synthetic\n')
        helper.chmod(0o700)
        cmd = ('account', 'permissions', 'service', '--full', '--create', '--kind', 'bot',
               '--protocol', 'botapi', '--expected-id', '202')
        (self.home / 'wrong-id').touch()
        self.invoke(*cmd, code=1)
        self.assertFalse(self.token.exists())
        self.assertEqual(self.config.read_text(), '{}')
        (self.home / 'wrong-id').unlink()
        result = self.invoke(*cmd)
        self.assertNotIn('synthetic', str(result))
        self.assertEqual(result['data']['protocol'], 'botapi')
        self.assertEqual(self.invoke(*self.send)['data']['status'], 'accepted')

    def test_delegated_bot_api(self):
        self.token.unlink()
        self.config.write_text(self.config.read_text().replace('expected_id: 202',
            'expected_id: 202, agent_writes: true, agent_login: true'))
        helper = self.home / 'login-helper'
        helper.write_text('#!/bin/sh\n[ "$2" = bot_token ] && printf 202:synthetic\n')
        helper.chmod(0o700)
        (self.home / 'wrong-id').touch()
        login = ('--agent', 'account', 'login', 'service')
        self.assertEqual(self.invoke(*login, code=1)['error']['code'], 'SENDER_MISMATCH')
        self.assertFalse(self.token.exists())
        (self.home / 'wrong-id').unlink()
        result = self.invoke(*login)
        self.assertNotIn('synthetic', str(result))
        self.assertEqual(result['data']['protocol'], 'botapi')
        self.assertEqual(self.invoke(*self.send)['data']['status'], 'accepted')
        self.assertEqual(self.trace.read_text().count('sendMessage'), 1)

    def test_bot_api_identity_direct_without_session(self):
        status = self.invoke('account', 'status', 'service')['data']
        self.assertTrue(status['configured'])
        self.assertFalse(status['session_exists'])
        self.assertFalse(self.trace.exists())
        checked = self.invoke('account', 'status', 'service', '--check')['data']
        self.assertEqual(checked['identity']['id'], '202')
        self.assertEqual(self.invoke(*self.selected, 'me')['data']['id'], 202)
        self.assertFalse(list(self.token.parent.glob('*.session')))
        self.token.chmod(0o644)
        self.assertEqual(self.invoke(*self.selected, 'me', code=1)['error']['code'], 'AUTH_REQUIRED')
        self.assertEqual(self.trace.read_text().splitlines(), ['getMe', 'getMe'])
    def test_bot_api_review_ipc(self):
        self.invoke(*self.selected, 'limits-set', '--burst', '12')
        self.start_server(expected_startup={'service': None})
        result = self.invoke(*self.send, '--dry-run')
        self.assertEqual(result['meta']['transport'], 'ipc')
        plan = result['data']
        self.assertEqual(plan['effect']['protocol'], 'botapi')
        self.assertEqual(plan['effect']['sender_id'], '202')
        self.assertNotIn('synthetic', str(plan))
        key = plan['plan_id']
        self.approve(key)
        (self.home / 'wrong-id').touch()
        self.assertEqual(self.invoke(*self.send, '--execute', key, code=1)['error']['code'], 'SENDER_MISMATCH')
        self.assertNotIn('sendMessage', self.trace.read_text())
        (self.home / 'wrong-id').unlink()
        data = self.invoke(*self.send, '--execute', key)['data']
        self.assertEqual((data['status'], data['verification']), ('accepted', 'bot_api_response'))
        self.assertEqual(self.invoke('receipt', key)['data']['protocol'], 'botapi')
        retry = self.invoke(*self.send, '--execute', key, code=1)
        self.assertEqual(retry['error']['code'], 'ALREADY_CLAIMED')
        self.assertEqual(self.trace.read_text().count('sendMessage'), 1)
        self.assertFalse((self.home / 'writes').exists())

    def test_bot_api_lost_response_never_retried(self):
        key = self.invoke(*self.send, '--dry-run')['data']['plan_id']
        self.approve(key)
        (self.home / 'lost').touch()
        result = self.invoke(*self.send, '--execute', key, code=1)
        self.assertEqual(result['error']['code'], 'OUTCOME_UNKNOWN')
        self.assertNotIn('synthetic', str(result))
        self.invoke(*self.send, '--execute', key, code=1)
        self.assertEqual(self.trace.read_text().count('sendMessage'), 1)

    def test_bot_api_unsupported_before_request(self):
        for args in [('history', '-1001234567890'), ('send', '@example', 'text', '--dry-run'),
                     ('send', '-1001234567890', 'text', '--reply-to', '5', '--dry-run')]:
            response = self.invoke(*self.selected, *args, code=1)
            self.assertEqual(response['error']['code'], 'UNSUPPORTED_BOT_ACTION')
        self.assertFalse(self.trace.exists())

    def test_bot_api_capabilities(self):
        args = (*self.selected, 'capabilities', '--chat', '-1001234567890')
        for flags in [('--local',), ()]:
            result = self.invoke(*args, *flags)['data']
            self.assertEqual(result['protocol'], 'botapi')
            self.assertEqual(result['capabilities']['read']['status'], 'denied')
            self.assertEqual(result['capabilities']['send']['status'], 'unknown')
            if flags:
                self.assertFalse(self.trace.exists())
        self.assertEqual(self.trace.read_text().splitlines(), ['getMe', 'getChat'])

    def test_bot_api_response_mismatch(self):
        key = self.invoke(*self.send, '--dry-run')['data']['plan_id']
        self.approve(key)
        (self.home / 'changed').touch()
        result = self.invoke(*self.send, '--execute', key, code=1)
        self.assertEqual(result['error']['code'], 'SUBMITTED_UNVERIFIED')
        self.assertEqual(result['data']['message_id'], '17')
        self.assertEqual(self.trace.read_text().count('sendMessage'), 1)
        self.assertEqual(self.trace.read_text().count('getMe'), 2)

    def test_bot_api_daemon_protocol_change(self):
        self.start_server(expected_startup={'service': None})
        self.config.write_text(self.config.read_text().replace('botapi', 'mtproto'))
        result = self.invoke(*self.send, '--dry-run', code=1)
        self.assertEqual(result['error']['code'], 'SESSION_CHANGED')
        self.assertFalse(self.trace.exists())

    def test_bot_api_disabled_after_rotation(self):
        self.start_server(expected_startup={'service': None})
        self.token.write_text('202:rotated')
        self.assertEqual(self.invoke(*self.selected, 'me', code=1)['error']['code'], 'SESSION_CHANGED')
        self.assertFalse(self.trace.exists())

    def test_bot_api_parallel_routes_and_personal_default(self):
        from concurrent.futures import ThreadPoolExecutor
        self.configure()
        self.config.write_text(self.config.read_text().replace('session_name: office',
            'session_name: office, kind: bot, expected_id: 202').replace('    home: {}',
            '    home: {}\n    service: {kind: bot, protocol: botapi, expected_id: 202}'))
        (self.home / 'office-bot').touch()
        self.start_server(expected_startup=dict(home=None, work=None, service=None))
        def preview(alias):
            return self.invoke('--agent', '--account', alias, 'send', '-1001234567890', 'test', '--dry-run')['data']
        with ThreadPoolExecutor(2) as workers:
            http, native = workers.map(preview, ('service', 'work'))
        self.assertEqual([item['effect']['sender_id'] for item in (http, native)], ['202', '202'])
        self.assertEqual([item['effect']['protocol'] for item in (http, native)], ['botapi', 'mtproto'])
        self.assertNotEqual(http['plan_id'], native['plan_id'])
        self.assertEqual(self.invoke('--agent', '--account', 'home', 'me')['data']['id'], 101)
        self.assertFalse((self.home / 'writes').exists())
        self.assertNotIn('sendMessage', self.trace.read_text())

    def test_bot_api_terminal_setup(self):
        import os, pty, select, subprocess
        self.config.unlink()
        self.token.unlink()
        master, slave = pty.openpty()
        try:
            options = dict(self.options, stdin=slave, stdout=slave, stderr=slave)
            with subprocess.Popen([*self.cli, 'setup'], **options) as proc:
                display = b''
                try:
                    for marker, text in [(b'user / bot', b'bot'), (b'mtproto / botapi', b'botapi'),
                                         (b'Expected bot numeric ID', b'202'), (b'Enter for direct', b''),
                                         (b'owner only): ', b'202:synthetic')]:
                        while marker not in display:
                            self.assertTrue(select.select([master], [], [], 5)[0], display)
                            display += os.read(master, 8192)
                        os.write(master, text + b'\n')
                    self.assertEqual(proc.wait(timeout=10), 0)
                    while select.select([master], [], [], 0)[0]:
                        display += os.read(master, 8192)
                finally:
                    if proc.poll() is None:
                        proc.kill()
        finally:
            os.close(master)
            os.close(slave)
        self.assertNotIn(b'synthetic', display + self.config.read_bytes())
        self.assertNotIn(b'API hash', display)
        self.assertEqual(self.invoke('account', 'status', 'default', '--check')['data']['auth'], 'verified')

    def test_bot_api_mixed_terminal_send_no_implicit_sender(self):
        import os, pty, subprocess
        self.configure()
        self.config.write_text(self.config.read_text().replace('    home: {}',
            '    home: {}\n    service: {kind: bot, protocol: botapi, expected_id: 202}'))
        master, slave = pty.openpty()
        try:
            options = dict(self.options, stdin=slave, stdout=slave, stderr=slave)
            for flags in ([], ['--accounts', 'home,service'], ['--account', 'service']):
                result = subprocess.run([*self.cli, *flags, 'send', '-1001234567890', 'hi'], timeout=10, **options)
                self.assertEqual(result.returncode, 1)
                self.assertIn(b'REVIEW_REQUIRED', os.read(master, 8192))
                self.assertFalse((self.home / 'writes').exists())
                self.assertFalse(self.trace.exists())
        finally:
            os.close(master)
            os.close(slave)
