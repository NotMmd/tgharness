"""Exercise the checkout installer against disposable agent homes only."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
NAME = 'telegram-harness'


class SkillInstall(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='skill home ')
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bin = self.home / 'bin'
        self.bin.mkdir()
        self.agent = self.home / 'private profile'
        self.target = self.agent / 'skills' / NAME
        self.fake('uv', 'touch "$HOME/installed"')
        self.fake('tgharness', 'test "$1" = --version && echo "tgharness fixture"')
        self.fake('npx', 'touch "$HOME/npx"; exit 1')

    def fake(self, name, script):
        file = self.bin / name
        file.write_text('#!/bin/sh\n' + script + '\n')
        file.chmod(0o700)

    def install(self, *args):
        return subprocess.run(['bash', str(ROOT / 'install.sh'), *args], cwd=self.home,
                              env={'PATH': f'{self.bin}:/usr/bin:/bin', 'HOME': str(self.home),
                                   'HERMES_HOME': str(self.agent)}, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=15)

    def test_upgrade_preserves_each_original_outside_skill_discovery(self):
        homes = [self.agent, self.home / '.agents', self.home / '.claude']
        for root in homes:
            target = root / 'skills' / NAME
            target.mkdir(parents=True)
            (target / '.local').write_text(root.name)
            (target / 'SKILL.md').write_text('custom')
            (target / 'link').symlink_to('.local')
        result = self.install('--upgrade', '--agent', 'hermes')
        self.assertEqual(result.returncode, 0, result.stderr)
        for root in homes:
            target = root / 'skills' / NAME
            self.assertEqual((target / 'SKILL.md').read_bytes(), (ROOT / 'skills' / NAME / 'SKILL.md').read_bytes())
            self.assertFalse((target / '.local').exists())
            backups = list((root / 'tgharness-backups').glob('telegram-harness.*/previous'))
            self.assertEqual(len(backups), 1)
            backup = backups[0]
            self.assertIn(str(backup), result.stdout)
            self.assertEqual(backup.parent.stat().st_mode & 0o077, 0)
            self.assertEqual((backup / '.local').read_text(), root.name)
            self.assertTrue((backup / 'link').is_symlink())
        self.assertFalse((self.home / 'npx').exists())

    def test_reinstall_and_manual_restore(self):
        for i in range(3):
            result = self.install('--agent', 'hermes-agent', '--no-setup')
            self.assertEqual(result.returncode, 0, result.stderr)
            backups = list((self.agent / 'tgharness-backups').glob('telegram-harness.*/previous'))
            self.assertEqual(len(backups), i)
            (self.target / 'custom.md').write_text(str(i))
        old = next(p for p in backups if (p / 'custom.md').read_text() == '0')
        self.target.rename(old.parent / 'replacement')
        old.rename(self.target)
        self.assertEqual((self.target / 'custom.md').read_text(), '0')

    def test_symlink_target_blocks_upgrade_before_install(self):
        self.target.parent.mkdir(parents=True)
        shared = self.home / 'shared'
        shared.mkdir()
        self.target.symlink_to(shared, target_is_directory=True)
        result = self.install('--upgrade')
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(self.target.is_symlink())
        self.assertFalse((self.home / 'installed').exists())

    def test_linked_backup_root_and_invalid_target_fail_before_cli(self):
        self.target.mkdir(parents=True)
        (self.agent / 'tgharness-backups').symlink_to(self.home, target_is_directory=True)
        self.assertNotEqual(self.install('--upgrade').returncode, 0)
        self.assertFalse((self.home / 'installed').exists())
        self.assertNotEqual(self.install('--agent', 'typo').returncode, 0)
        self.assertFalse((self.home / 'installed').exists())

    def test_io_failure_preserves_original(self):
        self.target.mkdir(parents=True)
        original = self.target / 'custom.md'
        original.write_text('local')
        for tool, script in [('cp', 'exit 1'), ('mv', 'case "$1" in */new) exit 1;; esac\nexec /bin/mv "$@"')]:
            with self.subTest(tool=tool):
                self.fake(tool, script)
                self.assertNotEqual(self.install('--upgrade').returncode, 0)
                self.assertTrue(original.exists())
                self.assertEqual(original.read_text(), 'local')
                (self.bin / tool).unlink()
        self.assertEqual(self.install('--upgrade').returncode, 0)
