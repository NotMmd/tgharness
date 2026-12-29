"""Public CLI promises and the independently versioned single-account migration."""
import argparse
from importlib import metadata
from pathlib import Path
import unittest

import tgharness
from tgharness.cli import build_parser


PUBLIC = frozenset("""
account accounts call copy delete describe dialogs download edit exec forward get-chat
get-messages history join leave login me methods python raw search send send-media serve
setup upload
""".split())
SINGLE = frozenset("""
act batch call capabilities context copy delete describe dialogs download edit exec forward
get-chat get-messages history join leave login me member methods probe-message python raw
react read resolve-chat search send send-media serve setup typing upload watch
""".split())


class ReleaseContract(unittest.TestCase):
    def test_distinct_candidate_matches_package_and_lock(self):
        root = Path(__file__).resolve().parents[1]
        version = tgharness.__version__
        self.assertNotIn(version, ("0.5.2", "0.7.3"), "candidate must not impersonate either baseline")
        self.assertEqual(metadata.version("tgharness"), version)
        for name in ("pyproject.toml", "uv.lock"):
            data = (root / name).read_text(encoding="utf-8")
            self.assertIn(f'name = "tgharness"\nversion = "{version}"', data)
        skill = (root / "skills/telegram-harness/SKILL.md").read_text(encoding="utf-8")
        self.assertIn(f'version: "{version}"', skill)
        migration = (root / "docs/migration.md").read_text(encoding="utf-8")
        self.assertIn(f"./tgharness-{version}-py3-none-any.whl", migration)
        result = [e for e in metadata.distribution("tgharness").entry_points if e.name == "tgharness"]
        self.assertEqual([e.value for e in result], ["tgharness.cli:main"])

    def test_documented_migration_paths(self):
        parser = build_parser()
        commands = next(a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction))
        self.assertFalse(PUBLIC - commands.keys())
        missing = SINGLE - commands.keys()
        self.assertEqual(missing, {"act", "member", "read", "resolve-chat", "typing"})
        guide = Path(__file__).resolve().parents[1] / "docs" / "migration.md"
        self.assertTrue(guide.is_file(), "missing single-account migration guide")
        doc = guide.read_text(encoding="utf-8")
        for name in missing | {"watch", "react", "batch", "context", "setup", "search", "send"}:
            self.assertIn(f"| `{name}` |", doc)
        for argv in ("help account login", "account login test --qr", "account add test --login --qr",
                     "dialogs --limit 20", "members @example --limit 5", "history @example --limit 5",
                     "watch --chat @example --new --limit 3", "context t.me/example/7/42 --focus quote",
                     "search @example plan --topic 7", "send @example text --topic 7 --dry-run",
                     "react @example 42 remove 👋 --dry-run", "examples batch"):
            with self.subTest(argv=argv):
                parser.parse_args(["--account", "work", *argv.split()])
