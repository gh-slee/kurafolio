"""AC-ENG-126-03, AC-ENG-126-04, AC-ENG-126-05 and AC-ENG-126-07: offline CLI tests."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import setup_opencode as setup  # noqa: E402

OPUS = 'synth/claude-opus-5-5'
SOL = 'synth/gpt-6.2-sol'
D = 'deep' + 'seek'
FLASH = f'alt/{D}-v4.1-flash'
LITE = f'alt/{D}-flash-lite'
CATALOG = sorted((OPUS, SOL, SOL + '-mini', FLASH, LITE, 'local/opus'))
HOSTED_OPUS = 'opencode/claude-opus-5-5'
HOSTED_SOL = 'opencode/gpt-6.2-sol-mini'
HOSTED_LINE = '  hosted by OpenCode (prompts leave this machine), not proposed: '
ROLES = {'planner': (OPUS, 'medium'), 'orchestrator': (OPUS, 'medium'),
         'sol-builder': (SOL, 'medium'), 'flash-builder': (FLASH, 'high'),
         'reviewer': (OPUS, 'medium')}


def binding(model, effort):
    return f'---\nmodel: {model}#{effort}\nmode: subagent\nhidden: true\n---\n'


class SetupOpenCodeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        shutil.copyfile(ROOT / 'AGENTS.md', self.repo / 'AGENTS.md')
        self.git('init', '-q')
        self.cfg = self.root / 'config'
        self.bin = self.root / 'fake-opencode'
        self.log = self.root / 'argv.jsonl'
        self.addCleanup(self.assert_no_service_calls)
        self.catalog = list(CATALOG)
        self.stale_service = False
        self.agents = {short: {
            'id': f'kurafolio/{short}', 'mode': 'primary' if short == 'orchestrator' else 'subagent',
            'hidden': False, 'model': self.model(model, effort),
        } for short, (model, effort) in ROLES.items()}
        self.confirmations = {'kurafolio/flash-builder': {'model': FLASH, 'table_model': D + '-flash'}}
        self.write_fake()

    def git(self, *args):
        subprocess.run(('git', *args), capture_output=True, cwd=self.repo, check=True)

    @staticmethod
    def model(reference, variant):
        provider, name = reference.split('/', 1)
        return {'providerID': provider, 'id': name, 'variant': variant}

    @property
    def binding_dir(self):
        return self.cfg / 'agents' / 'kurafolio'

    @property
    def confirmation_file(self):
        return self.cfg / 'kurafolio-roles.json'

    def fake_prelude(self):
        return f'''#!{sys.executable}
import json
from pathlib import Path
import sys
args = sys.argv[1:]
assert Path.cwd() == Path({str(self.repo)!r}).resolve()
with Path({str(self.log)!r}).open('a') as log:
    log.write(json.dumps(args) + '\\n')
'''

    def write_fake(self):
        fixture = self.root / 'fixture.json'
        fixture.write_text(json.dumps(list(self.agents.values())), encoding='utf-8')
        self.bin.write_text(self.fake_prelude() + f'''
standalone = args[:1] == ['--standalone']
if standalone:
    args = args[1:]
if args == ['debug', 'agents']:
    agents = json.loads(Path({str(fixture)!r}).read_text())
    if {self.stale_service!r} and not standalone:
        for agent in agents:
            agent.pop('model', None)
    print(json.dumps(agents))
elif args == ['models']:
    print(*{self.catalog!r}, sep='\\n')
elif args == ['debug', 'paths', 'config']:
    print({str(self.cfg)!r})
else:
    raise SystemExit(1)
''', encoding='utf-8')
        self.bin.chmod(0o700)

    def write_confirmations(self):
        self.confirmation_file.write_text(json.dumps({
            'version': 1, 'confirmed': self.confirmations,
        }), encoding='utf-8')

    def complete(self):
        self.binding_dir.mkdir(parents=True)
        for name, (model, effort) in ROLES.items():
            (self.binding_dir / (name + '.md')).write_text(binding(model, effort), encoding='utf-8')
        self.write_confirmations()

    def cli(self, *args, expected=0):
        self.write_fake()
        result = subprocess.run((sys.executable, str(ROOT / 'scripts/setup_opencode.py'),
                                 '--opencode', str(self.bin), '--repo', str(self.repo), *args),
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        self.assertNotIn('Traceback', result.stderr)
        if self.log.exists():
            for argv in self.calls():
                command = argv[1:] if argv[0] == '--standalone' else argv
                self.assertIn(command, [['debug', 'paths', 'config'], ['debug', 'agents'], ['models']])
        return result.stdout

    def calls(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def assert_no_service_calls(self):
        self.assertFalse({'reload', 'service'} & {arg for argv in self.calls() for arg in argv})

    def test_ac_eng_126_03_and_04_parse_role_table(self):
        roles = setup.parse_roles((self.repo / 'AGENTS.md').read_text(encoding='utf-8'))
        self.assertEqual({r.agent_id: (r.table_model, r.effort) for r in roles}, {
            'kurafolio/' + name: (D + '-flash' if name == 'flash-builder' else model.split('/')[1],
                                 effort) for name, (model, effort) in ROLES.items()
        })

    def test_ac_eng_126_04_complete_setup(self):
        self.complete()
        self.assertEqual(json.loads(self.cli('--check', '--json'))['findings'], [])
        self.assertEqual(self.calls(), [['debug', 'paths', 'config'], ['models'], ['debug', 'agents']])

    def test_ac_eng_126_04_unrelated_agents_do_not_mask_role_bindings(self):
        self.complete()
        self.agents['other'] = {'id': 'other'}
        self.agents['other-duplicate'] = {'id': 'other', 'hidden': 'not boolean'}
        self.assertEqual(json.loads(self.cli('--check', '--json'))['findings'], [])
        original = self.agents['planner'].copy()
        del self.agents['planner']['hidden']
        self.assertIn('Invalid agent', self.cli('--check', expected=2))
        self.agents['planner'] = original
        self.agents['planner-duplicate'] = original
        self.assertIn('Invalid agent', self.cli('--check', expected=2))

    def test_ac_eng_126_04_and_05_model_id_punctuation(self):
        self.complete()
        model = 'synth/opus@20250514+revision'
        self.catalog.append(model)
        self.cli('--check')
        self.cli('--init')
        self.agents['planner']['model'] = self.model(model, 'medium')
        self.cli('--init', '--apply', f'planner={model}')
        self.assertEqual((self.binding_dir / 'planner.md').read_bytes(), binding(model, 'medium').encode())
        self.cli('--check')

    def test_ac_eng_126_04_rejects_variant_in_catalog_model_name(self):
        with self.assertRaisesRegex(ValueError, 'Expected one provider/model per line'):
            setup.parse_catalog('p/m#x\n')
        self.assertFalse(setup.valid_binding(binding('p/m#x', 'medium')))

    def test_ac_eng_126_04_stale_service_fails_with_reload_hint(self):
        self.complete()
        self.stale_service = True
        output = self.cli('--check', expected=1)
        self.assertEqual(output.count('unbound-model kurafolio/'), 5)
        self.assertTrue(output.endswith(
            'If you changed bindings while OpenCode was running, run `opencode reload` '
            'or restart OpenCode, then run --check again.\n'))
        self.assertEqual(self.calls(), [['debug', 'paths', 'config'], ['models'], ['debug', 'agents']])

    def test_ac_eng_126_04_resolved_agent_findings(self):
        self.complete()
        cases = (
            ('reviewer', None, 'missing-agent'),
            ('planner', ('model', None), 'unbound-model'),
            ('sol-builder', ('model', self.model('synth/gpt-9', 'medium')), 'unknown-model'),
            ('flash-builder', ('model', self.model(FLASH, 'medium')), 'effort-mismatch'),
            ('planner', ('model', self.model(SOL, 'medium')), 'unconfirmed-model'),
            ('orchestrator', ('mode', 'subagent'), 'mode-mismatch'),
            ('orchestrator', ('hidden', True), 'mode-mismatch'),
        )
        for name, change, code in cases:
            with self.subTest(name=name, change=change):
                original = self.agents[name].copy()
                if change is None:
                    del self.agents[name]
                elif change[1] is None:
                    del self.agents[name][change[0]]
                else:
                    self.agents[name][change[0]] = change[1]
                output = self.cli('--check', expected=1)
                self.assertIn(f'{code} kurafolio/{name}', output)
                if code == 'effort-mismatch':
                    self.assertIn('medium, expected high', output)
                self.agents[name] = original

    def test_ac_eng_126_04_confirmation_checks(self):
        self.complete()
        for record in ({}, {'kurafolio/flash-builder': {'model': FLASH, 'table_model': D + '-pro'}}):
            self.confirmations = record
            self.write_confirmations()
            self.assertIn('unconfirmed-model kurafolio/flash-builder', self.cli('--check', expected=1))
        self.confirmations = {'kurafolio/flash-builder': {'model': FLASH, 'table_model': D + '-flash'},
                              'kurafolio/planner': {'model': 'local/opus', 'table_model': 'claude-opus-5-5'}}
        self.write_confirmations()
        self.agents['planner']['model'] = self.model('local/opus', 'medium')
        self.cli('--check')
        self.confirmation_file.write_text('{"version": 2}', encoding='utf-8')
        self.assertIn('Malformed', self.cli('--check', expected=2))

    def test_ac_eng_126_04_binding_content(self):
        self.complete()
        stale = self.binding_dir / 'stale.md'
        stale.write_text(binding(OPUS, 'medium'), encoding='utf-8')
        self.assertIn('stray-binding kurafolio/stale', self.cli('--check', expected=1))
        stale.unlink()
        planner = self.binding_dir / 'planner.md'
        text = binding(OPUS, 'medium')
        for bad in (text + 'body\n', text.replace('hidden:', 'prompt:\nhidden:'),
                    text.replace('subagent', 'primary'), text.replace('true', 'false')):
            with self.subTest(bad=bad):
                planner.write_text(bad, encoding='utf-8')
                self.assertIn('binding-content kurafolio/planner', self.cli('--check', expected=1))

    def test_ac_eng_126_04_open_code_environment_errors(self):
        args = ('--check', '--opencode', str(self.bin), '--repo', str(self.repo),
                '--config-dir', str(self.cfg))
        self.bin.unlink()
        with patch('sys.stdout'):
            self.assertEqual(setup.main(list(args)), 2)
        for body in ('raise SystemExit(1)', 'print("not JSON")', 'import time; time.sleep(5)'):
            self.bin.write_text(self.fake_prelude() +
                                f'if sys.argv[1:] == ["models"]: print({OPUS!r})\n'
                                f'else: {body}\n', encoding='utf-8')
            self.bin.chmod(0o700)
            with self.subTest(body=body), patch.object(setup, 'TIMEOUT', 1), patch('sys.stdout'):
                self.assertEqual(setup.main(list(args)), 2)

    def test_ac_eng_126_05_proposals_never_write(self):
        for agent in self.agents.values():
            del agent['model']
        output = self.cli('--init', expected=1)
        for name in ('orchestrator', 'planner', 'reviewer'):
            self.assertIn(f'kurafolio/{name}: proposed: {OPUS}', output)
        self.assertIn(f'kurafolio/sol-builder: proposed: {SOL}\n', output)
        self.assertIn('kurafolio/flash-builder: no unique match:', output)
        for model in (FLASH, LITE):
            self.assertIn(model, output)
        self.assertFalse(self.cfg.exists())

    def test_ac_eng_126_05_hosted_matches_are_listed_separately(self):
        self.catalog.extend((HOSTED_OPUS, HOSTED_SOL))
        for agent in self.agents.values():
            del agent['model']
        text = self.cli('--init', expected=1)
        report = json.loads(self.cli('--init', '--json', expected=1))
        for role in ('orchestrator', 'planner', 'reviewer'):
            agent_id = f'kurafolio/{role}'
            self.assertIn(f'{agent_id}: proposed: {OPUS}\n{HOSTED_LINE}{HOSTED_OPUS}\n', text)
            self.assertEqual(report['proposals'][agent_id],
                             {'status': 'proposed', 'candidates': [OPUS], 'hosted': [HOSTED_OPUS]})
        self.assertIn(f'kurafolio/sol-builder: proposed: {SOL}\n{HOSTED_LINE}{HOSTED_SOL}\n', text)
        self.assertEqual(report['proposals']['kurafolio/sol-builder'],
                         {'status': 'proposed', 'candidates': [SOL], 'hosted': [HOSTED_SOL]})
        self.assertEqual(report['proposals']['kurafolio/flash-builder'],
                         {'status': 'no unique match', 'candidates': [LITE, FLASH], 'hosted': []})
        self.assertEqual(text.count(HOSTED_LINE), 4)
        self.assertFalse(self.cfg.exists())

    def test_ac_eng_126_05_hosted_only_match_is_not_proposed(self):
        self.catalog.remove(OPUS)
        self.catalog.extend((HOSTED_OPUS, HOSTED_SOL))
        for agent in self.agents.values():
            del agent['model']
        text = self.cli('--init', expected=1)
        report = json.loads(self.cli('--init', '--json', expected=1))
        for role in ('orchestrator', 'planner', 'reviewer'):
            agent_id = f'kurafolio/{role}'
            self.assertIn(f'{agent_id}: no unique match: (none)\n{HOSTED_LINE}{HOSTED_OPUS}\n', text)
            self.assertEqual(report['proposals'][agent_id],
                             {'status': 'no unique match', 'candidates': [], 'hosted': [HOSTED_OPUS]})
        self.assertFalse(self.cfg.exists())

    def test_ac_eng_126_04_and_05_explicit_hosted_choices_remain_valid(self):
        self.complete()
        self.catalog.extend((HOSTED_OPUS, HOSTED_SOL))
        self.agents['planner']['model'] = self.model(HOSTED_OPUS, 'medium')
        self.agents['sol-builder']['model'] = self.model(HOSTED_SOL, 'medium')
        result = self.cli('--init', '--apply', f'planner={HOSTED_OPUS}', f'sol-builder={HOSTED_SOL}', '--json')
        self.assertEqual(json.loads(result)['findings'], [])
        self.assertEqual((self.binding_dir / 'planner.md').read_bytes(), binding(HOSTED_OPUS, 'medium').encode())
        self.assertEqual((self.binding_dir / 'sol-builder.md').read_bytes(), binding(HOSTED_SOL, 'medium').encode())
        self.assertEqual(json.loads(self.confirmation_file.read_text())['confirmed'], {
            **self.confirmations, 'kurafolio/sol-builder': {'model': HOSTED_SOL, 'table_model': 'gpt-6.2-sol'},
        })
        self.agents['sol-builder']['model'] = self.model(SOL, 'medium')
        (self.binding_dir / 'sol-builder.md').write_text(binding(SOL, 'medium'), encoding='utf-8')
        self.write_confirmations()
        self.assertEqual(json.loads(self.cli('--check', '--json'))['findings'], [])

    def test_ac_eng_126_05_exact_then_confirmed_apply(self):
        self.cli('--init', '--apply', f'planner={OPUS}', expected=1)
        self.assertEqual([path.name for path in self.binding_dir.iterdir()], ['planner.md'])
        self.assertEqual((self.binding_dir / 'planner.md').read_bytes(), binding(OPUS, 'medium').encode())
        self.assertFalse(self.confirmation_file.exists())
        self.cli('--init', '--apply', f'kurafolio/flash-builder={FLASH}')
        self.assertEqual((self.binding_dir / 'flash-builder.md').read_bytes(), binding(FLASH, 'high').encode())
        self.assertEqual(json.loads(self.confirmation_file.read_text())['confirmed'], self.confirmations)
        self.cli('--init', '--apply', 'reviewer=local/opus')
        self.assertEqual(json.loads(self.confirmation_file.read_text())['confirmed']['kurafolio/flash-builder'],
                         self.confirmations['kurafolio/flash-builder'])

    def test_ac_eng_126_05_apply_verifies_in_fresh_runtime(self):
        self.stale_service = True
        output = self.cli('--init', '--apply', *(f'{name}={model}' for name, (model, _) in ROLES.items()))
        self.assertTrue(output.endswith(
            'Bindings written and verified in a fresh OpenCode process. '
            'Run `opencode reload` or restart OpenCode, then run --check.\n'))
        self.assertEqual(self.calls()[-2:], [['--standalone', 'models'], ['--standalone', 'debug', 'agents']])
        for name, (model, effort) in ROLES.items():
            self.assertEqual((self.binding_dir / (name + '.md')).read_text(), binding(model, effort))
        self.assertEqual(json.loads(self.confirmation_file.read_text())['confirmed'], self.confirmations)

    def test_ac_eng_126_05_apply_keeps_writes_if_fresh_runtime_fails(self):
        del self.agents['planner']['model']
        output = self.cli('--init', '--apply', f'planner={OPUS}', expected=1)
        self.assertIn('unbound-model kurafolio/planner', output)
        self.assertNotIn('Bindings written and verified', output)
        self.assertEqual((self.binding_dir / 'planner.md').read_text(), binding(OPUS, 'medium'))
        self.assertEqual(self.calls()[-2:], [['--standalone', 'models'], ['--standalone', 'debug', 'agents']])

    def test_ac_eng_126_05_refuses_invalid_apply(self):
        for argument in ('planner=synth/missing', f'judge={OPUS}', 'planner'):
            with self.subTest(argument=argument):
                self.cli('--init', '--apply', f'reviewer={OPUS}', argument, expected=2)
                self.assertFalse(self.cfg.exists())

    def test_ac_eng_126_05_refuses_repository_or_linked_worktree_target(self):
        self.git('-c', 'user.name=Synthetic', '-c', 'user.email=test@example.invalid',
                 'commit', '-qm', 'Initial', '--allow-empty')
        linked = self.root / 'linked'
        self.git('worktree', 'add', '-q', '--detach', str(linked))
        for target in (self.repo / 'local-config', linked / 'local-config'):
            self.cli('--init', '--apply', f'planner={OPUS}', '--config-dir', str(target), expected=2)
            self.assertFalse(target.exists())


if __name__ == '__main__':
    unittest.main()
