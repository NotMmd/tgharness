import json
from .base import OfflineCase


class PublicTools(OfflineCase):
    def test_miniapp_target_only(self):
        reply = self.invoke('--agent', 'miniapp', 'https://t.me/SampleBot/Store?startapp=private_test&mode=compact')
        self.assertNotIn('private_test', json.dumps(reply))
        self.assertEqual(reply['data'], dict(bot='SampleBot', app='Store', kind='named',
                                             mode='compact', has_start_param=True, verified=False))
        self.assertFalse(self.config.exists())

    def test_wallet_offline(self):
        address = '0:' + '01' * 32
        data = self.invoke('--agent', 'wallet', address)['data']
        self.assertEqual(data, dict(address=address, network='mainnet', lookup=None))
        invalid = self.invoke('--agent', 'wallet', 'private_invalid', '--lookup', 'balance', code=1)
        self.assertEqual(invalid['error']['code'], 'INVALID_ADDRESS')
        self.assertNotIn('private_invalid', str(invalid))
        self.assertFalse(self.config.exists())

    def test_toncenter_not_silent_when_disconnected(self):
        reply = self.invoke('--agent', 'wallet', '0:' + '01'*32, '--lookup', 'balance', code=1)
        self.assertEqual(reply['error']['code'], 'WALLET_UNAVAILABLE')

    def test_public_tools_profile(self):
        self.configure()
        agent = ('--agent', '--account', 'work', 'profile')
        main = self.invoke('--direct', *agent, '74', '--miniapp', '@main')
        self.assertEqual(main['data']['miniapp'], {'kind': 'main', 'available': True})
        self.start_server()
        named = self.invoke(*agent, '74', '--miniapp', 'Store')
        self.assertEqual(named['data']['miniapp'], dict(kind='named', short_name='Store', title='Example',
                         requests_write_access=True, inactive=True, has_settings=True))
        self.assertEqual(named['meta']['transport'], 'ipc')
        self.assertNotIn('PRIVATE', str(named))
        self.assertNotIn('access_hash', str(named))
        for peer, name in [('74', 'Bad/name'), ('73', '@main'), ('74', 'Mismatch')]:
            self.assertFalse(self.invoke(*agent, peer, '--miniapp', name, code=1)['ok'])

    def test_explicit_public_lookup(self):
        (self.home / 'fake-toncenter').touch()
        raw = '0:' + '01' * 32
        data = self.invoke('--agent', 'wallet', raw, '--lookup', 'balance')
        self.assertEqual(data['data']['grams'], '1.000000001')
        self.assertEqual(data['meta']['transport'], 'https')
        self.assertFalse(self.config.exists())

    def test_wallet_discovery_discloses_network(self):
        items = self.invoke('--agent', 'commands', 'wallet', '--effect', 'read')['data']
        self.assertEqual(items[0]['name'], 'wallet')
        self.assertIn('toncenter.com', items[0]['summary'])