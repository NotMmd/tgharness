import json
import time
from .base import OfflineCase


class ReleaseChecks(OfflineCase):
    def test_release_check_is_opt_in(self):
        path = self.home / 'data/tgharness/release.json'
        path.parent.mkdir(parents=True, mode=0o700)
        path.write_text(json.dumps({'tag': 'v99.3.2', 'checked': int(time.time())}))
        self.assertNotIn('update', self.invoke('doctor')['data'])
        info = self.invoke('--agent', '--compact', 'doctor', '--check-updates')['data']['update']
        self.assertTrue(info['cached'])
        self.assertEqual(info['status'], 'available')
        self.assertEqual(info['url'], 'https://github.com/NotMmd/tgharness/releases/tag/v99.3.2')
        self.assertFalse(self.config.exists())

    def test_release_check_storage_no_follow(self):
        self.configure()
        home = self.home / 'sessions'
        home.mkdir()
        (home / 'office.session').write_bytes(b'x' * 101)
        (home / 'office.session-wal').write_bytes(b'yy')
        (home / 'home.session').symlink_to(self.config)
        (home / '.media-cache-v1').symlink_to(self.home)
        reviews = self.home / '.test.yaml.reviews'
        reviews.mkdir(mode=0o700)
        (reviews / 'plans.db').write_bytes(b'x' * 55)
        data = self.invoke('--agent', 'doctor', '--storage')['data']['storage']
        self.assertEqual(data['sessions_bytes'], 103)
        self.assertEqual(data['reviews_bytes'], 55)
        self.assertEqual(data['media_bytes'], 0)
        self.assertTrue(data['partial'])
        self.assertNotIn(str(home), str(data))
        self.assertEqual((reviews / 'plans.db').stat().st_size, 55)
        self.assertFalse((home / '.tgharness-checkpoints').exists())
