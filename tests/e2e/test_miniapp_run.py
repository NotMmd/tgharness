from .base import OfflineCase


class Run(OfflineCase):
    def setUp(self):
        super().setUp()
        self.configure()
        (self.home / "fake-browser").touch()
        self.invoke('--agent', '--account', 'work', 'limits-set', '--burst', '12', '--read', '120')
        self.cmd = ('--agent', '--account', 'work', 'miniapp-run', '74', 'Store', 'https://shop.example.org')

    def test_named_review(self):
        cmd = (*self.cmd, '--steps', '[{"click":"Products"},{"expect":"List"}]')
        key = self.invoke('--direct', *cmd, '--dry-run')['data']['plan_id']
        self.start_server()
        self.invoke(*cmd, '--execute', key, code=1)
        self.approve(key)
        self.invoke(*self.cmd, '--execute', key, code=1)
        self.assertFalse((self.home / 'launches').exists())
        result = self.invoke(*cmd, '--execute', key)
        self.assertEqual(result['data']['steps_completed'], 2)
        self.assertNotIn('PRIVATE', str(result))
        self.assertEqual(self.invoke('receipt', key)['data']['status'], 'completed')
        self.invoke(*cmd, '--execute', key, code=1)
        self.assertEqual((self.home / 'launches').read_text(), 'Store')

    def test_bad_origin_stops_before_browser(self):
        self.start_server()
        cmd = (*self.cmd[:-2], '@main', 'https://other.example.org')
        key = self.invoke(*cmd, '--dry-run')['data']['plan_id']
        self.approve(key)
        error = self.invoke(*cmd, '--execute', key, code=1)
        self.assertEqual(error['error']['code'], 'OUTCOME_UNKNOWN')
        self.assertNotIn('PRIVATE', str(error))
        self.assertEqual((self.home / 'launches').read_text(), '@main')
        self.assertFalse((self.home / 'browser').exists())

    def test_reject(self):
        self.start_server()
        for suffix in [('http://example.org',), ('https://127.0.0.1',), ('https://a.example.org/path',),
                       ('https://a.example.org','--steps','[{"eval":"alert()"}]')]:
            self.invoke(*self.cmd[:-1], *suffix, '--dry-run', code=1)
        self.assertFalse((self.home / 'launches').exists())
