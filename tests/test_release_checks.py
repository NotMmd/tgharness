import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tgharness.core import review
from tgharness.core.errors import HarnessError


class Checks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_release_check_capacity_preserves_receipts(self):
        cfg = SimpleNamespace(config_path=self.root / 'local.yaml')
        with patch.object(review, 'MAX_PLANS', 1, create=True), patch.object(review.time, 'time', return_value=100) as now:
            effect = {'operation': 'send'}
            key = review.preview(cfg, effect)['plan_id']
            review.grant(cfg, key, effect)
            review.claim(cfg, key, effect)
            now.return_value += 1000
            with self.assertRaises(HarnessError):
                review.preview(cfg, effect)
            self.assertEqual(review.status(cfg, key)['status'], 'outcome_unknown')
            now.return_value += 86400
            self.assertEqual(review.preview(cfg, effect)['status'], 'pending')

    def test_release_check_cache_expiry_and_outage(self):
        from tgharness.core import updates
        with patch.object(updates, 'DATA_HOME', self.root), patch.object(updates, '_latest', return_value='v1.10.0') as fetch, patch.object(updates.time, 'time', return_value=100) as now:
            self.assertEqual(updates.check('1.9.0')['status'], 'available')
            self.assertEqual(updates.check('1.10.0rc2')['status'], 'available')
            self.assertEqual(updates.check('1.10.0')['status'], 'current')
            self.assertEqual(updates.check('2.0.0')['status'], 'ahead')
            fetch.assert_called_once()
            now.return_value += 86400
            fetch.side_effect = OSError('PRIVATE')
            for _ in range(2):
                info = updates.check('1.9.0')
                self.assertEqual(info['status'], 'unavailable')
                self.assertNotIn('PRIVATE', str(info))
            self.assertEqual(fetch.call_count, 2)
            now.return_value += 901
            updates.check('1.9.0')
            self.assertEqual(fetch.call_count, 3)

    def test_release_check_rejects_untrusted_content(self):
        from tgharness.core import updates
        for tag, flag, status in [('v2.0.0', True, 200), ('../bad', False, 200), ('v1.2.3rc1', False, 200), ('v1.2.3', False, 302), ('v1.2.3', False, 200)]:
            with self.subTest(tag=tag, status=status), patch.object(updates, 'DATA_HOME', self.root), patch.object(updates, 'HTTPSConnection') as conn:
                (self.root / 'release.json').unlink(missing_ok=True)
                reply = conn.return_value.getresponse.return_value
                reply.status = status
                reply.read.return_value = json.dumps(dict(tag_name=tag, draft=False, prerelease=flag, html_url='PRIVATE')).encode()
                info = updates.check('0.9.0')
                self.assertEqual(info['status'], 'available' if tag == 'v1.2.3' and status == 200 else 'unavailable')
                self.assertNotIn('PRIVATE', str(info))
                self.assertEqual(conn.call_args.args, ('api.github.com',))
                conn.return_value.close.assert_called_once()
