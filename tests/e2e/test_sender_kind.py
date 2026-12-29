from .base import OfflineCase


class SenderKind(OfflineCase):
    send = ('--agent', '--account', 'work', 'send', '@example', 'hello')

    def setUp(self):
        super().setUp()
        self.configure()

    def pin(self, kind, uid=202):
        self.config.write_text(self.config.read_text().replace('session_name: office',
            f'session_name: office, kind: {kind}, expected_id: {uid}'))

    def test_sender_kind_wrong_session_or_id(self):
        self.pin('bot')
        self.assertEqual(self.invoke(*self.send, '--dry-run', code=1)['error']['code'], 'SENDER_MISMATCH')
        (self.home / 'office-bot').touch()
        self.configure()
        self.assertEqual(self.invoke(*self.send, '--dry-run', code=1)['error']['code'], 'SENDER_MISMATCH')
        self.pin('bot', 12345)
        self.assertEqual(self.invoke(*self.send, '--dry-run', code=1)['error']['code'], 'SENDER_MISMATCH')
        self.assertFalse((self.home / 'writes').exists())

    def test_sender_kind_stale_daemon(self):
        self.start_server()
        self.pin('bot')
        self.assertEqual(self.invoke(*self.send, '--dry-run', code=1)['error']['code'], 'SESSION_CHANGED')
        self.assertFalse((self.home / 'writes').exists())

    def test_sender_kind_check_again_before_write(self):
        self.pin('bot')
        marker = self.home / 'office-bot'
        marker.touch()
        self.start_server()
        data = self.invoke(*self.send, '--dry-run')['data']
        self.assertEqual(data['effect']['sender_kind'], 'bot')
        self.approve(data['plan_id'])
        marker.unlink()
        result = self.invoke(*self.send, '--execute', data['plan_id'], code=1)
        self.assertEqual(result['error']['code'], 'SENDER_MISMATCH')
        self.assertFalse((self.home / 'writes').exists())

    def test_sender_kind_bot_delivery(self):
        self.pin('bot')
        (self.home / 'office-bot').touch()
        local = self.invoke('account', 'status', 'work')['data']
        self.assertEqual(local['kind'], 'bot')
        self.assertEqual(local['protocol'], 'mtproto')
        plan = self.invoke(*self.send, '--dry-run')['data']['plan_id']
        self.approve(plan)
        self.assertEqual(self.invoke(*self.send, '--execute', plan)['data']['sender_id'], '202')
        self.assertEqual(len((self.home / 'writes').read_text().splitlines()), 1)
