import base64
import binascii
import importlib.util
import json
import unittest
from unittest.mock import patch

from tgharness.core import public_tools as tools
from tgharness.core.errors import HarnessError

RAW = '0:' + '01' * 32


class PublicTests(unittest.TestCase):
    def test_bad_links_do_not_leak(self):
        for v in ['https://t.me.evil/SampleBot/Name', 't.me/SomeName/123', 't.me/SampleBot', 't.me/addtheme/Test', 't.me/nft/Gift',
                  'tg://resolve?domain=ExampleBot&startapp=X&startapp=Y', 't.me/ExampleBot?start=Pay',
                  'https://user@t.me/BotName?startapp', 't.me/ExampleBot/App#tgWebAppData=secret',
                  't.me/ExampleBot/App?tgWebAppData=secret', 't.me/ExampleBot/%2Fsecret']:
            with self.assertRaises(HarnessError) as err:
                tools.miniapp(v)
            self.assertNotIn(v, str(err.exception))
        self.assertEqual(tools.miniapp('tg://resolve?domain=SampleBot&startapp')['kind'], 'main')

    def test_wallet_addresses(self):
        for flag in (17, 81, 145, 209):
            body = bytes([flag, 0]) + bytes.fromhex(RAW[2:])
            encoded = base64.urlsafe_b64encode(body + binascii.crc_hqx(body, 0).to_bytes(2, 'big')).decode()
            if flag < 128:
                self.assertEqual(tools.address(encoded), RAW)
            else:
                with self.assertRaises(HarnessError):
                    tools.address(encoded)
            with self.assertRaises(HarnessError):
                tools.address(encoded[:-1] + ('B' if encoded[-1] == 'A' else 'A'))
        for value in ['https://example.invalid', RAW + '?key=x', '0:xyz', 'name.ton', 'A' * 48]:
            with self.assertRaises(HarnessError):
                tools.address(value)

    @patch('http.client.HTTPSConnection')
    def test_external_projection(self, https):
        response = https.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = b'{"ok":true,"result":"9007199254740993123"}'
        data = tools.wallet(RAW, 'balance')
        self.assertEqual(data['grams'], '9007199254.740993123')
        self.assertEqual(https.call_args.args[0], 'toncenter.com')
        self.assertEqual(https.return_value.request.call_args.args[:2],
                         ('GET', '/api/v2/getAddressBalance?address=0%3A' + '01' * 32))
        tx = {'utime': 1710000000, 'fee': '98', 'transaction_id': {'lt': '44', 'hash': 'AQ' + 'A'*41 + '='},
              'in_msg': {'value': '100', 'message': 'private'}, 'out_msgs': [{'value':'2', 'body':'private'}]}
        response.read.return_value = json.dumps(dict(ok=True, result=[tx])).encode()
        data = tools.wallet(RAW, 'transactions')
        self.assertEqual(data['transactions'][0]['out_nanograms'], '2')
        self.assertNotIn('private', str(data))
        self.assertIn('&limit=5', https.return_value.request.call_args.args[1])
        for status, body in [(200,b'{"ok":true,"result":true}'), (302,b''), (429,b'private'), (200,b'x'*530000)]:
            response.status, response.read.return_value = status, body
            with self.assertRaises(HarnessError) as err:
                tools.wallet(RAW, 'balance')
            self.assertNotIn('private', str(err.exception))
        self.assertEqual(https.return_value.close.call_count, 6)


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'requires MCP')
class WalletBridge(unittest.IsolatedAsyncioTestCase):
    async def test_restrict_before_lookup(self):
        from tgharness.mcp_server import Bridge
        with self.assertRaises(ValueError):
            Bridge([], allow_wallet=['shop='+RAW, 'shop='+RAW])
        self.assertNotIn('tg_wallet', Bridge([], profile='reader', allow_wallet=['shop='+RAW]).tools)
        self.assertNotIn('tg_wallet', Bridge([], miniapps=True, tools='tg_miniapp', allow_wallet=['shop='+RAW]).tools)
        bridge = Bridge([], allow_wallet=['shop='+RAW], discovery=True)
        with patch('http.client.HTTPSConnection') as https:
            args = dict(wallet='shop', lookup='balance')
            self.assertNotIn('tg_wallet', bridge.tools)
            await bridge.execute('tool_describe', {'name':'tg_wallet'}, '1')
            self.assertFalse((await bridge.invoke(None, 'tg_wallet', dict(args, wallet='other')))['ok'])
            https.assert_not_called()
            response = https.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true,"result":"1"}'
            result = await bridge.invoke(None, 'tg_wallet', args)
            self.assertEqual(result['data']['grams'], '0.000000001')
            self.assertEqual(result['meta']['transport'], 'https')
            self.assertEqual(https.call_count, 1)

    def test_metadata_requires_new_daemon(self):
        from tgharness.core.ipc import _read_prefix
        request = dict(op='profile', inputs=dict(miniapp='Store'))
        mixed = dict(requests=[dict(op='identity'), dict(op='profile', args=request['inputs'])])
        for command, args in [('profile', request['inputs']), ('mcp_read', request), ('batch', mixed)]:
            self.assertEqual(_read_prefix(command, args, 'old'), 'scoped.miniapp.v1.')