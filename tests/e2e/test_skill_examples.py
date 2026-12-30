"""Run the public skill's quick examples as argv / structured calls, never as shell text.

For a separate routing evaluation, give each planner only one SKILL.md and the
id/prompt fields of tests/skill_scenarios.json. Assume verified account work,
scoped MCP and preview access unless specified. Request first action and args
without execution. Score first against `first`, then check args and `check`
separately. Passing these offline examples does not measure planner accuracy.
"""
import json
import re
import shlex
import unittest

import yaml

from . import test_mcp_stdio as wire
from .base import OfflineCase, ROOT


SKILL = ROOT / 'skills' / 'telegram-harness'


def examples(lang):
    for path in (SKILL / 'SKILL.md', SKILL / 'references/RECIPES.md'):
        for block in re.findall(r'^```' + lang + r'\n(.*?)^```$', path.read_text(encoding='utf-8'), re.M | re.S):
            yield from (line for line in block.splitlines() if line.strip() and not line.startswith('#'))


class SkillExamples(OfflineCase):
    def test_portable_skill_and_local_references(self):
        text = (SKILL / 'SKILL.md').read_text(encoding='utf-8')
        start, header, body = text.split('---\n', 2)
        self.assertFalse(start)
        fields = yaml.safe_load(header)
        self.assertEqual(fields['name'], SKILL.name)
        self.assertLessEqual(set(fields), {'name', 'description', 'license', 'compatibility', 'metadata', 'allowed-tools'})
        self.assertTrue(all(isinstance(v, str) for v in fields['metadata'].values()))
        self.assertLess(len(text.encode()), 6000)
        links = set(re.findall(r'\((references/[A-Za-z_]+\.md)(?:#[^)]+)?\)', body))
        self.assertEqual(links, {p.relative_to(SKILL).as_posix() for p in (SKILL / 'references').glob('*.md')})
        for path in [SKILL / 'SKILL.md', *SKILL.glob('references/*.md')]:
            for target in re.findall(r'\]\(([^) ]+)\)', path.read_text(encoding='utf-8')):
                if '://' in target:
                    continue
                name, _, anchor = target.partition('#')
                dest = (path.parent / name).resolve() if name else path
                self.assertTrue(dest.is_relative_to(SKILL) and dest.is_file(), target)
                if anchor:
                    headings = re.findall(r'^#+ (.+)$', dest.read_text(encoding='utf-8'), re.M)
                    self.assertIn(anchor, {re.sub(r'[^\w -]', '', h.lower()).replace(' ', '-') for h in headings}, target)

    def test_operator_reference_examples_parse_without_login(self):
        from tgharness.cli import build_parser
        parser = build_parser()
        seen = set()
        for filename in ('AUTH.md', 'ACCOUNTS.md'):
            text = (SKILL / 'references' / filename).read_text(encoding='utf-8')
            for block in re.findall(r'^```bash\n(.*?)^```$', text, re.M | re.S):
                for line in block.splitlines():
                    if not line.startswith('tgharness '):
                        continue
                    with self.subTest(line=line):
                        args = parser.parse_args(shlex.split(line)[1:])
                        if getattr(args, 'qr', False):
                            seen.add('qr')
                        if getattr(args, 'kind', None) == 'bot':
                            self.assertTrue(args.expected_id)
                            seen.add(args.protocol)
        self.assertEqual(seen, {'qr', 'mtproto', 'botapi'})

    def prepare(self):
        self.configure()
        self.start_server()
        self.invoke('--agent', '--account', 'work', 'limits-set', '--burst', '12', '--read', '120')

    def test_quick_cli_examples(self):
        from tgharness.cli import build_parser
        self.prepare()
        parser = build_parser()
        seen = set()
        plan = None
        for line in examples('bash'):
            exe, *argv = shlex.split(line)
            self.assertEqual(exe, 'tgharness')
            self.assertIn('--agent', argv)
            self.assertNotIn('--execute', argv)
            op = parser.parse_args(argv).command
            self.assertIn(op, {'doctor', 'history', 'inspect', 'context', 'search', 'limits', 'receipt', 'send'})
            if op == 'send':
                self.assertIn('--dry-run', argv)
            if op == 'receipt':
                self.assertIsNotNone(plan)
                self.assertEqual(argv[-1], 'PLAN_ID')
                argv[-1] = plan
            result = self.invoke(*argv)
            seen.add(op)
            if op in ('send', 'receipt'):
                self.assertEqual(result['data']['status'], 'pending')
                if op == 'send':
                    plan = result['data']['plan_id']
            if op == 'search':
                self.assertEqual([row['id'] for row in result['data']], ['68'])
        self.assertTrue({'doctor', 'history', 'inspect', 'context', 'search', 'send', 'receipt'} <= seen)
        self.assertFalse((self.home / 'writes').exists())

    open_mcp = wire.Wire.open_mcp
    close_mcp = wire.Wire.close_mcp
    send_request = wire.Wire.send_request
    rpc = wire.Wire.rpc
    tool = wire.Wire.tool

    @unittest.skipUnless(wire.SDK, 'install the mcp extra')
    def test_quick_mcp_examples(self):
        self.prepare()
        self.open_mcp('--allow', wire.ALLOW, '--writes', 'preview')
        seen = set()
        plan = None
        for line in examples('jsonl'):
            case = json.loads(line)
            name, args = case['name'], case['arguments']
            self.assertIn(name, {'tg_history', 'tg_inspect', 'tg_context', 'tg_search', 'tg_send', 'tg_receipt'})
            self.assertNotIn('execute', args)
            if name == 'tg_receipt':
                self.assertIsNotNone(plan)
                self.assertEqual(args['plan_id'], 'PLAN_ID')
                args['plan_id'] = plan
            result = self.tool(name.removeprefix('tg_'), **args)
            self.assertTrue(result['ok'], result)
            seen.add(name)
            if name in ('tg_send', 'tg_receipt'):
                self.assertEqual(result['data']['status'], 'pending')
                if name == 'tg_send':
                    plan = result['data']['plan_id']
            if name == 'tg_search':
                self.assertEqual([row['id'] for row in result['data']], ['68'])
        self.assertEqual(seen, {'tg_history', 'tg_inspect', 'tg_context', 'tg_search', 'tg_send', 'tg_receipt'})
        self.assertFalse((self.home / 'writes').exists())
