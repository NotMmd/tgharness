from unittest import TestCase
from unittest.mock import patch, Mock
from tgharness.core import webview


class Boundary(TestCase):
    def test_dns_private_and_mixed_are_blocked(self):
        with patch('socket.getaddrinfo') as dns:
            for endpoint in ('127.0.0.1', '169.254.169.254', '10.1.0.22', '224.0.0.1'):
                dns.return_value = [(0, 0, 0, '', (ip, 443)) for ip in ('1.1.1.1', endpoint)]
                with self.assertRaises(ValueError):
                    webview.resolve('shop.example.org')

    def test_cross_origin_never_dispatched(self):
        with patch('http.client.HTTPSConnection.request') as send:
            for url in ('http://shop.example.org/', 'https://shop.example.org.evil.org/',
                        'https://shop.example.org@other.example.org/', 'https://shop.example.org:88/'):
                with self.assertRaises(ValueError):
                    webview.fetch(Mock(url=url), 'shop.example.org', '1.1.1.1')
            send.assert_not_called()

    def test_redirect_not_followed(self):
        request = Mock(url='https://shop.example.org/path', method='GET', post_data_buffer=None)
        request.all_headers.return_value = {}
        with patch('http.client.HTTPSConnection.request') as send, patch('http.client.HTTPSConnection.getresponse') as reply:
            reply.return_value.status = 307
            with self.assertRaises(ValueError):
                webview.fetch(request, 'shop.example.org', '1.1.1.1')
            self.assertEqual(send.call_count, 1)
