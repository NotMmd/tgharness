import os
import pty
import subprocess

from .base import OfflineCase, TIMEOUT


class HelpCLI(OfflineCase):
    def setUp(self):
        super().setUp()
        self.config.write_text('telegram: [PRIVATE_BROKEN')
        self.socket.touch()

    def plain(self, *args):
        result = subprocess.run([*self.cli, *args], timeout=TIMEOUT, **self.options)
        self.assertEqual(result.returncode, 0, result.stderr[:160])
        self.assertEqual(result.stderr, '')
        self.assertNotIn('\x1b', result.stdout)
        return result.stdout

    def test_cli_help_overview_and_local_topics(self):
        overview = self.plain('--help')
        self.assertLessEqual(len(overview.splitlines()), 24)
        self.assertEqual(self.plain('help'), overview)
        for word in ('TGHarness', 'help all', 'setup', 'doctor', 'schema', 'examples', '--agent', '--json'):
            self.assertIn(word, overview)
        self.assertIn('--no-rate-limit', self.plain('help', 'all'))
        for args in [('history',), ('account', 'add'), ('send',)]:
            self.assertEqual(self.plain('help', *args), self.plain(*args, '-h'))
        out = self.invoke('--json', '--request-id', 'test', 'help', 'account', 'add')
        self.assertEqual(out['meta']['request_id'], 'test')
        self.assertIn('--protocol', out['data']['usage'])
        self.assertFalse((self.home / 'writes').exists())

    def test_cli_help_terminal_and_no_color(self):
        for plain in (True, False):
            master, slave = pty.openpty()
            try:
                opts = {**self.options, 'stdout': slave, 'stdin': slave,
                        'env': {**self.options['env'], 'TERM': 'xterm', 'COLUMNS': '42'}}
                if plain:
                    opts['env']['NO_COLOR'] = '1'
                result = subprocess.run(self.cli, timeout=TIMEOUT, **opts)
                self.assertEqual(result.returncode, 0, result.stderr[:160])
                output = os.read(master, 8192).decode()
                self.assertIn('TGHarness', output)
                self.assertEqual('\x1b' in output, not plain)
                if plain:
                    self.assertLessEqual(max(map(len, output.splitlines())), 42)
            finally:
                os.close(master)
                os.close(slave)
    def test_cli_help_repair_never_runs_a_guess(self):
        typo = self.invoke('--agent', '--compact', 'histroy', 'PRIVATE', code=2)['error']
        self.assertEqual(typo['suggested_action'], {'op': 'stop'})
        self.assertIn('examples history', typo['next_action'])
        err = self.invoke('--agent', '--request-id', 'check', 'history', 'PRIVATE', '--limit', 'PRIVATE', code=2)
        self.assertEqual(err['meta']['request_id'], 'check')
        self.assertIn('integer', err['error']['message'])
        self.assertIn('examples history', err['error']['next_action'])
        bad = self.invoke('--agent', '--json', 'help', 'PRIVATE', code=2)
        self.assertNotIn('PRIVATE', str((typo, err, bad)))
        result = subprocess.run([*self.cli, 'histroy', 'PRIVATE'], timeout=TIMEOUT, **self.options)
        self.assertEqual(result.returncode, 2)
        self.assertIn('help history', result.stderr)
        self.assertLess(len(result.stderr), 180)
        self.assertNotIn('PRIVATE', result.stderr)
        self.assertFalse((self.home / 'writes').exists())

    def test_cli_help_topic_points_to_local_examples(self):
        for command in ('history', 'send', 'account status'):
            output = self.plain('help', *command.split())
            self.assertIn('tgharness examples ' + command, output)
            self.assertIn('tgharness schema ' + command, output)
        self.assertNotIn('tgharness examples raw', self.plain('help', 'raw'))
