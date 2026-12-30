from .base import OfflineCase
import base64
import binascii


FROM = '0:' + '01' * 32
body = bytes([81, 0]) + bytes.fromhex('02' * 32)
TO = base64.urlsafe_b64encode(body + binascii.crc_hqx(body, 0).to_bytes(2, 'big')).decode()


class Money(OfflineCase):
    def test_agent_draft_only(self):
        args = ('--agent', 'wallet', FROM, '--to', TO, '--grams', '1.000000003')
        reply = self.invoke(*args)
        self.assertEqual(reply['data']['request'], {'network': '-239', 'from': FROM,
                         'messages': [{'address': TO, 'amount': '1000000003'}]})
        self.assertFalse(reply['data']['submitted'])
        self.assertFalse(self.config.exists())
        for extra in [('--to', TO), ('--grams', '2'), ('--to', TO, '--grams', '1e2'),
                      ('--to', TO, '--grams', '0'), ('--to', FROM, '--grams', '2'),
                      ('--to', TO, '--grams', '1.0000000001'),
                      ('--to', TO, '--grams', '2', '--lookup', 'balance')]:
            with self.subTest(extra=extra):
                self.assertFalse(self.invoke('--agent', 'wallet', FROM, *extra, code=1)['ok'])

    def test_operator_gate(self):
        for flags in [(), ('--agent',), ('--json',)]:
            reply = self.invoke(*flags, 'money', FROM, '--manifest', 'https://example.org/tonconnect-manifest.json',
                                '--to', TO, '--grams', '1', code=1)
            self.assertEqual(reply['error']['code'], 'LOCAL_TERMINAL_REQUIRED')
