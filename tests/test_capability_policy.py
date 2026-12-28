import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tgharness.core import limits


class AccountSelection(unittest.IsolatedAsyncioTestCase):
    async def test_nested_read_requires_one_explicit_account(self):
        from unittest.mock import Mock
        from tgharness.core.router import dispatch_request
        request = {"op": "capabilities", "inputs": {"chat_id": 12}, "allowed": ["12"]}
        for names in (None, ["work", "second"]):
            pool = Mock()
            result = await dispatch_request(pool, "mcp_read", request, account_names=names)
            self.assertEqual(result["error"]["code"], "ACCOUNT_REQUIRED")
            pool.get.assert_not_called()


class CapabilityPolicy(unittest.TestCase):
    def setUp(self):
        self.data = dict(auth='verified', fork={'read': 'supported', 'send': 'supported'},
                         telegram={'read': dict(status='allowed', reason='member'),
                                   'send': dict(status='allowed', reason='member')}, runtime={}, limits={})

    def row(self, key='read', **kwargs):
        from tgharness.core.capabilities import report
        return report(self.data, **kwargs)['capabilities'][key]

    def test_incomplete_evidence_never_allows(self):
        self.assertEqual(self.row()['status'], 'allowed')
        for field in ('auth', 'fork', 'telegram', 'limits', 'runtime'):
            with self.subTest(field=field):
                value = self.data.pop(field)
                self.assertEqual(self.row()['status'], 'unknown')
                self.data[field] = value
        self.data['fork']['read'] = 'unsupported'
        self.assertEqual(self.row()['reason'], 'fork_unsupported')

    def test_no_policy_bleed_between_clients(self):
        self.assertEqual(self.row(tools={'tg_capabilities'})['status'], 'denied')
        self.assertEqual(self.row(tools={'tg_history'})['status'], 'allowed')
        self.assertEqual(self.row('send', tools={'tg_send'}, writes='preview')['status'], 'denied')
        self.assertEqual(self.row('send', tools={'tg_send'}, writes='reviewed')['reason'], 'approval_required')
        self.data['runtime']['send'] = dict(status='denied', reason='slow_mode')
        self.assertEqual(self.row('send')['reason'], 'slow_mode')
        self.assertEqual(self.row()['status'], 'allowed')

    def test_limit_snapshot_is_per_chat_read_only_and_expires(self):
        with tempfile.TemporaryDirectory() as home, patch.object(limits, 'now', return_value=1000) as clock:
            path = Path(home) / 'offline.session'
            limits.configure(path, {'per_chat': 1})
            limits.charge_chat(path, -123)
            before = limits.status(path)
            self.assertEqual(limits.blockers(path, '-123'), {'per_chat_limit': limits.WINDOW})
            self.assertEqual(limits.blockers(path, '-124'), {})
            self.assertEqual(before, limits.status(path))
            limits.freeze(path, 5)
            self.data['limits'] = limits.blockers(path, '-123')
            self.assertEqual(self.row()['retry_after'], 5)
            self.assertEqual(self.row('send')['retry_after'], limits.WINDOW)
            clock.return_value += limits.WINDOW
            self.assertEqual(limits.blockers(path, '-123'), {})
            self.assertFalse(path.exists())
