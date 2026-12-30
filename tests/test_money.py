from unittest import TestCase
from unittest.mock import patch


class Operator(TestCase):
    def test_declining_never_opens_bridge(self):
        from tgharness.core import money
        from tgharness.core.errors import HarnessError
        with patch('builtins.input', return_value='no'), patch('subprocess.run') as child, patch('builtins.print'):
            for url in ['https://example.org/tonconnect-manifest.json', 'https://user@host/file.json',
                        'http://example.org/file.json', 'https://example.org/t.json?token=bad']:
                with self.assertRaises(HarnessError):
                    money.connect('0:'+'01'*32, url, None, None)
            child.assert_not_called()
