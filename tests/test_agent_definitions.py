"""Static checks of the published role agent files against AGENTS.md (ENG-115).

These tests prove the files say what the role table says. They cannot prove that a
fresh Claude Code or Codex session loads them; that evidence is recorded in the PR.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import check_publication as guard  # noqa: E402
import docker_context  # noqa: E402

CLAUDE_AGENTS = {
    'planner': '.claude/agents/planner.md',
    'builder': '.claude/agents/builder.md',
    'reviewer': '.claude/agents/reviewer.md',
}
CODEX_BUILDER = '.codex/agents/builder.toml'
OPENCODE_PREFIX = '.opencode/agents/kurafolio/'
OPENCODE_CONFIG = '.opencode/opencode.jsonc'
OPENCODE_BUILDER = '.opencode/prompts/builder.md'
OPENCODE_ROWS = (
    ('Planner', 'claude-opus-5-6', 'medium', 'opencode/opus-5.6', OPENCODE_PREFIX + 'planner.md', 'planner'),
    ('Orchestrator', 'claude-opus-5-6', 'medium', 'none; routes only', OPENCODE_PREFIX + 'orchestrator.md', 'orchestrator'),
    ('Builder', 'gpt-6.2-sol', 'medium', 'opencode/gpt-6.2-sol', OPENCODE_CONFIG, 'sol-builder'),
    ('Builder', '', 'high', 'opencode/deepseek-flash', OPENCODE_CONFIG, 'flash-builder'),
    ('Reviewer', 'claude-opus-5-6', 'medium', 'opencode/opus-5.6', OPENCODE_PREFIX + 'reviewer.md', 'reviewer'),
)

# ENG-127: the kept invariants, the phrases it removes, and the loop's fixed phrases.
KEEP_PHRASES = (
    'A planner never builds and a builder never plans',
    "A ticket's first Build plan merges to `main` before a build is claimed",
    'A build branch never changes a gated section',
)
REMOVED_PHRASES = (
    'planned and built in one session',
    'planned and built in the same session',
    'different orchestrator sessions',
    'Only the owner answers.',
)
LOOP_PHRASES = (
    'planning-only commit',
    '`precedent`',
    '`owner`',
    'Plan amendment (round <N>)',
    'resumes the same builder child',
    'without waiting for a merge',
    'three rounds',
)
# The Codex routing bullet on origin/main ac381f1, flattened; ENG-127 leaves it alone.
CODEX_BULLET_ON_MAIN = (
    '"pick up <ID>" starts the project `builder` agent. Codex loads it only when '
    'the project or worktree is trusted; if it is not available, stop. A builder '
    'given a ticket without a Build plan reports that it needs planning and does '
    'not build it. Planning and review run in Claude Code. The agent file pins its '
    'model, so for an override the owner starts the Codex session on the requested '
    "model and effort; that session does the builder's work itself, following "
    '`.codex/agents/builder.toml`, only when it runs the requested model. -'
)


def role_rows() -> list[dict[str, str]]:
    """Every row of the AGENTS.md "Models and roles" table, in order."""
    text = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
    section = text.split('## Models and roles', 1)[1].split('\n## ', 1)[0]
    rows = []
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) == 6 and cells[0] in {'Planner', 'Orchestrator', 'Builder', 'Reviewer'}:
            role, tool, model, effort, agent_file, board = cells
            model_id = re.search(r'`([^`]+)`', model)
            rows.append({
                'role': role,
                'tool': tool,
                'model': model_id.group(1) if model_id else '',
                'effort': effort,
                'file': agent_file.split('`')[1] if agent_file.startswith('`') else '',
                'agent_id': agent_file.split('`')[3] if agent_file.count('`') == 4 else '',
                'board': board.strip('`'),
            })
    return rows


def role_table() -> dict[tuple[str, str], dict[str, str]]:
    """Claude Code and Codex rows, keyed by (role, tool); each pair appears once.

    OpenCode has two builder rows (ENG-124), so its rows are read with role_rows().
    """
    rows = {}
    for row in role_rows():
        if row['tool'] != 'OpenCode':
            key = (row['role'], row['tool'])
            if key in rows:
                raise AssertionError('Duplicate role table row: {}'.format(key))
            rows[key] = row
    return rows


def frontmatter(relative: str) -> dict[str, str]:
    text = (ROOT / relative).read_text(encoding='utf-8')
    match = re.match(r'---\n(.*?)\n---\n', text, re.S)
    if not match:
        raise AssertionError('No frontmatter in ' + relative)
    fields = {}
    for line in match.group(1).splitlines():
        key, _, value = line.partition(':')
        fields[key.strip()] = value.strip()
    return fields


def jsonc(text):
    # Match complete strings before comment markers so quoted paths are preserved.
    return json.loads(re.sub(r'"(?:\\.|[^"\\])*"|//[^\n]*|/\*.*?\*/',
                             lambda m: m[0] if m[0].startswith('"') else ' ', text, flags=re.S))


def opencode_markdown(relative):
    _, header, body = (ROOT / relative).read_text(encoding='utf-8').split('---\n', 2)
    start, rules = header.split('permissions:\n', 1)
    fields = dict(line.split(': ', 1) for line in start.splitlines())
    fields['hidden'] = json.loads(fields['hidden'])
    fields['permissions'] = []
    for line in rules.splitlines():
        rule = re.fullmatch(r'  - \{action: (\w+), resource: ("(?:\\.|[^"\\])*"), effect: (\w+)\}', line)
        if not rule:
            raise AssertionError(f'Unexpected permission in {relative}: {line}')
        fields['permissions'].append(dict(action=rule[1], resource=json.loads(rule[2]), effect=rule[3]))
    return fields, body


def permission_rows(permissions):
    return [(rule['action'], rule['resource'], rule['effect']) for rule in permissions]


def opencode_leaks(text):
    boards = {row[3] for row in OPENCODE_ROWS}
    findings = []
    if re.search(r'(?m)^\s*["\']?model["\']?\s*:|["\']model["\']\s*:', text):
        findings.append('model key')
    if re.search(r'\b[a-z][a-z0-9+.-]*://', text, re.I):
        findings.append('URL')
    if re.search(r'(?<![\w.*~/+-])~?/[^\s`"\'<>]+', text):
        findings.append('absolute path')
    if re.search(r'[\w.-]+/[\w.-]+#\w+', text) or any(
        match[0].rstrip(':.') not in boards
        for match in re.finditer(r'[\w.-]+/(?:claude|gpt|deepseek|opus|sonnet|haiku|fable)[\w.:-]*', text, re.I)
    ):
        findings.append('provider-qualified model')
    return findings


def provider_id_findings(text: str) -> list[str]:
    """Every provider-qualified DeepSeek ID or OpenRouter route, except the board name."""
    # Built from parts so this file does not match itself.
    provider_id = re.compile(r'[A-Za-z0-9_.-]+/(?:[A-Za-z0-9_.-]+/)*deepseek[A-Za-z0-9_.:-]*'
                             r'|\bopen' + r'router/[A-Za-z0-9_./:-]+', re.I)
    findings = []
    for match in provider_id.finditer(text):
        found = match.group(0).rstrip('.:')
        if found.lower() != 'opencode/deepseek-flash':
            findings.append(found)
    return findings


class AgentDefinitionTests(unittest.TestCase):
    def test_role_table_names_every_role_and_tool(self):
        """AC-ENG-115-01: the table holds the owner's roles, models and effort."""
        rows = role_table()
        self.assertEqual(set(rows), {('Planner', 'Claude Code'), ('Builder', 'Claude Code'),
                                     ('Builder', 'Codex'), ('Reviewer', 'Claude Code')})
        self.assertEqual(rows[('Planner', 'Claude Code')]['model'], 'claude-opus-5-6')
        self.assertEqual(rows[('Planner', 'Claude Code')]['effort'], 'medium')
        self.assertEqual(rows[('Builder', 'Claude Code')]['model'], 'claude-sonnet-5-5')
        self.assertEqual(rows[('Builder', 'Claude Code')]['effort'], 'medium')
        self.assertEqual(rows[('Builder', 'Codex')]['model'], 'gpt-6.2-sol')
        self.assertEqual(rows[('Builder', 'Codex')]['effort'], 'medium')
        self.assertEqual(rows[('Reviewer', 'Claude Code')]['model'], 'claude-opus-5-6')
        self.assertEqual(rows[('Reviewer', 'Claude Code')]['effort'], 'medium')

    def test_role_table_routes_every_opencode_role(self):
        """AC-ENG-124-01, AC-ENG-124-06 and AC-ENG-126-03: all role-table entries."""
        opencode = [(row['role'], row['model'], row['effort'], row['board'], row['file'], row['agent_id'])
                    for row in role_rows() if row['tool'] == 'OpenCode']
        self.assertEqual(opencode, [(*row[:-1], 'kurafolio/' + row[-1]) for row in OPENCODE_ROWS])
        self.assertEqual(len(role_rows()), 9)
        table = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        for row in (
            '| Planner | Claude Code | Claude Opus 5.6 (`claude-opus-5-6`) | medium | `.claude/agents/planner.md` | `claude-code/opus-5.6` |',
            '| Builder | Claude Code | Claude Sonnet 5.5 (`claude-sonnet-5-5`) | medium | `.claude/agents/builder.md` | `claude-code/sonnet-5.5` |',
            '| Builder | Codex | GPT-6.2 Sol (`gpt-6.2-sol`) | medium | `.codex/agents/builder.toml` | `codex/gpt-6.2-sol` |',
            '| Reviewer | Claude Code | Claude Opus 5.6 (`claude-opus-5-6`) | medium | `.claude/agents/reviewer.md` | `claude-code/opus-5.6` |',
        ):
            self.assertIn(row, table.splitlines())
        self.assertIn('| Builder | OpenCode | DeepSeek Flash | high |', table)

    def test_opencode_routing_keeps_the_gates(self):
        """AC-ENG-124-02, AC-ENG-124-03 and AC-ENG-124-04: routing, Reviews rule, daily use."""
        agents = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                        '## Models and roles'))
        for phrase in ('starts the `kurafolio/orchestrator` agent', 'does none of a role\'s work',
                       'fresh context', 'first Build plan merges to `main`',
                       'If a role agent or its model is missing, the session stops'):
            self.assertIn(phrase, agents)
        reviews = self.flat((ROOT / 'tickets/README.md').read_text(encoding='utf-8'))
        self.assertIn('the orchestrator, not the builder child, starts the reviewer', reviews)
        self.assertIn('write "NOT RUN"', reviews)
        guide = (ROOT / 'docs/agent-development.md').read_text(encoding='utf-8')
        section = self.flat(guide.split('## OpenCode orchestration', 1)[1].split('\n## ', 1)[0])
        for topic in ('**Start.**', '**New ticket.**', '**Plan only.**', '**Approve and build.**',
                      '**Plan gap during a build.**',
                      '**Resume.**', '**Inspect child results.**', '**Override the model.**',
                      '**Quota or provider failure.**', '**Fallback.**', '**Roll back.**',
                      '### Known limits'):
            self.assertIn(topic, section)

    def test_ac_eng_126_01_workflow_agents_and_permissions(self):
        """AC-ENG-126-01: exact runtime definitions and ordered permission rules."""
        config = jsonc((ROOT / OPENCODE_CONFIG).read_text(encoding='utf-8'))
        self.assertEqual(config['default_agent'], 'kurafolio/orchestrator')
        self.assertEqual(set(config['agents']), {'kurafolio/sol-builder', 'kurafolio/flash-builder'})
        self.assertEqual(permission_rows(config['permissions']), [
            *(('shell', pattern, 'ask') for pattern in (
                'git push *', 'gh pr create *', 'gh pr edit *', 'gh pr comment *', 'gh pr close *',
                'gh api *', 'git reset --hard*', 'git clean *', 'git branch -D *',
                'git worktree remove *', 'rm -rf *', 'rm -r *')),
            *(('shell', pattern, 'deny') for pattern in (
                'git push *--force*', 'git push *-f', 'git push * -f *', 'git push *--mirror*',
                'git push *--delete*', 'git push * :*', 'git push *+*', 'git rebase *',
                'gh pr merge *', 'gh release *', 'gh repo delete *')),
            *(('edit', pattern, 'deny') for pattern in ('AGENTS.override.md', '*/AGENTS.override.md', '.opencode/*')),
        ])
        no_dispatch = [('subagent', '*', 'deny'), ('question', '*', 'deny')]
        no_edit = [('edit', '*', 'deny')]
        builders = no_edit + [('edit', 'work/worktrees/*', 'allow'),
                              ('edit', 'private/publication/*', 'allow'),
                              ('edit', '*/AGENTS.override.md', 'deny')] + no_dispatch
        expected = {
            'sol-builder': builders, 'flash-builder': builders,
            'orchestrator': no_edit + [('edit', 'private/publication/*', 'allow'),
                                        ('edit', 'work/opencode/*', 'allow'),
                                        ('subagent', '*', 'deny')] + [
                ('subagent', 'kurafolio/' + name, 'allow')
                for name in ('planner', 'sol-builder', 'flash-builder', 'reviewer')
            ] + [('subagent', 'explore', 'allow')],
            'planner': no_edit + [('edit', '*tickets/*.md', 'allow'),
                                   ('edit', 'private/publication/*', 'allow')] + no_dispatch,
            'reviewer': no_edit + no_dispatch + [
                ('shell', 'git ' + command + ' *', 'deny') for command in (
                    'commit', 'push', 'add', 'rm', 'mv', 'checkout', 'switch', 'reset', 'restore', 'stash',
                    'merge', 'pull', 'cherry-pick', 'revert', 'apply', 'am', 'tag', 'update-ref')
            ] + [('shell', 'git branch *' + flag + '*', 'deny') for flag in (
                '-d', '-D', '--delete', '-m', '-M', '--move', '-f', '--force')
            ] + [('shell', 'git worktree *', 'deny'), ('shell', 'git worktree list *', 'allow'),
                 ('shell', 'gh *', 'deny')] + [('shell', 'gh pr ' + command + ' *', 'allow')
                                               for command in ('view', 'diff', 'checks')
            ] + [('shell', '*tickets.py ' + command + ' *', 'deny')
                 for command in ('claim', 'release', 'heartbeat', 'takeover', 'cleanup')
            ] + [('shell', pattern, 'deny') for pattern in ('rm *', 'mv *', 'sed -i*', 'tee *')],
        }
        builder = (ROOT / OPENCODE_BUILDER).read_text(encoding='utf-8')
        for _, model, effort, board, relative, short in OPENCODE_ROWS:
            with self.subTest(short=short):
                model = model or 'deepseek-flash'
                label = f'configured: {model}, effort {effort}'
                if relative == OPENCODE_CONFIG:
                    fields = config['agents']['kurafolio/' + short]
                    self.assertEqual(fields['system'], f'Configured model: {model}, effort {effort}. '
                                     f'Board name: {board}.\n\n{{file:./prompts/builder.md}}')
                    prompt = builder.replace('configured: <configured model>, effort <effort>', label) + board
                else:
                    fields, prompt = opencode_markdown(relative)
                self.assertTrue(fields['description'])
                self.assertEqual(fields['mode'], 'primary' if short == 'orchestrator' else 'subagent')
                self.assertIs(fields['hidden'], False)
                self.assertEqual(permission_rows(fields['permissions']), expected[short])
                self.assertIn('Start your first output with one line:\n`Model:', prompt)
                self.assertIn(label, prompt.split('Start your first output with one line:', 1)[1].splitlines()[1])
                self.assertIn(board, prompt)

    def test_ac_eng_126_02_tracked_opencode_leak_scan(self):
        """AC-ENG-126-02: scan tracked files; reject synthetic private values."""
        tracked = subprocess.check_output(['git', 'ls-files', '-z', '--', '.opencode/'], cwd=ROOT)
        files = set(tracked.decode().rstrip('\0').split('\0'))
        expected = {row[4] for row in OPENCODE_ROWS} | {OPENCODE_BUILDER}
        self.assertEqual(files, expected)
        for relative in sorted(files):
            text = (ROOT / relative).read_text(encoding='utf-8')
            self.assertEqual(opencode_leaks(text), [], relative)
            self.assertEqual(guard.content_issues(text.encode(), relative), [], relative)
        for text in ('model: x/y#z', '{"model": "x"}', 'https://example.invalid',
                     '/' + 'Users' + '/example', '/var/example', '~/example', 'alt/claude-x', 'alt/model#high'):
            with self.subTest(text=text):
                self.assertTrue(opencode_leaks(text))

    def test_ac_eng_126_08_and_09_startup_and_setup_guide(self):
        """AC-ENG-126-08, AC-ENG-126-09: fail-closed instruction and three-layer setup guide."""
        _, prompt = opencode_markdown(OPENCODE_PREFIX + 'orchestrator.md')
        self.assertIn('python3 scripts/setup_opencode.py --check', prompt.split('## Routing')[0])
        self.assertIn('route nothing', prompt.split('## Routing')[0])
        startup = self.flat(prompt.split('## Routing')[0])
        self.assertIn('show the findings to the owner only', startup)
        self.assertIn('Never copy live `--check` findings into tickets, pull requests or ticket Log lines.', startup)
        self.assertIn('AC-ENG-126-10 pull request evidence is synthetic only.', startup)
        doc = (ROOT / 'docs/agent-development.md').read_text(encoding='utf-8')
        section = self.flat(self.section(doc, '## OpenCode orchestration'))
        for phrase in ('Agent-assisted setup', 'Back up and restore', 'Moving from a private `.opencode/`',
                       'fail-open', 'not enforcement', 'Tracked workflow', 'Per-person bindings',
                       'Per-device credentials', 'opencode reload', 'Roll back'):
            self.assertIn(phrase, section)

    def test_every_agent_accepts_the_owner_model_override(self):
        """Each agent checks against the owner's requested model when one is named."""
        agents_md = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        section = agents_md.split('### Owner model override', 1)[1].split('\n## ', 1)[0]
        for rule in ('Only the owner', 'never the role', 'lasts for that request only',
                     'actual\n  `tool/model`', 'never falls back to the default'):
            self.assertIn(rule, section)
        for relative in (*CLAUDE_AGENTS.values(), CODEX_BUILDER):
            with self.subTest(agent=relative):
                body = (ROOT / relative).read_text(encoding='utf-8')
                self.assertIn('Owner model\noverride', body)
                self.assertIn('requested: <model>, effort <effort>', body)

    def test_claude_code_agents_match_the_table(self):
        """AC-ENG-115-04 (static part): each Claude Code agent pins the table's model and effort."""
        rows = role_table()
        for name, relative in CLAUDE_AGENTS.items():
            with self.subTest(agent=name):
                fields = frontmatter(relative)
                row = rows[(name.capitalize(), 'Claude Code')]
                self.assertEqual(row['file'], relative)
                self.assertEqual(fields['name'], name)
                self.assertTrue(fields['description'])
                self.assertEqual(fields['model'], row['model'])
                self.assertEqual(fields['effort'], row['effort'])
                body = (ROOT / relative).read_text(encoding='utf-8')
                # Each agent states its model in its first output and stops on a mismatch.
                self.assertIn('Start your first output with one line', body)
                self.assertIn('configured: {}, effort {}'.format(row['model'], row['effort']), body)
        self.assertIn('Edit', frontmatter(CLAUDE_AGENTS['reviewer'])['disallowedTools'])
        self.assertIn('Write', frontmatter(CLAUDE_AGENTS['reviewer'])['disallowedTools'])

    def test_codex_builder_matches_the_table(self):
        """AC-ENG-115-05 (static part): the Codex builder pins the table's model and effort."""
        row = role_table()[('Builder', 'Codex')]
        self.assertEqual(row['file'], CODEX_BUILDER)
        data = tomllib.loads((ROOT / CODEX_BUILDER).read_text(encoding='utf-8'))
        for key in ('name', 'description', 'developer_instructions'):
            self.assertTrue(data.get(key), key)  # Required by Codex.
        self.assertEqual(data['name'], 'builder')
        self.assertEqual(data['model'], row['model'])
        self.assertEqual(data['model_reasoning_effort'], row['effort'])
        # Codex ignores these in an agent file; setting them would mislead a reader.
        self.assertFalse({'sandbox_mode', 'approval_policy', 'model_provider'} & set(data))
        self.assertIn('--agent ' + row['board'], data['developer_instructions'])

    def test_builders_use_their_board_name_and_refuse_unplanned_tickets(self):
        """AC-ENG-115-01: builders record their model and never build without a merged plan."""
        rows = role_table()
        claude = (ROOT / CLAUDE_AGENTS['builder']).read_text(encoding='utf-8')
        self.assertIn('--agent ' + rows[('Builder', 'Claude Code')]['board'], claude)
        codex = tomllib.loads((ROOT / CODEX_BUILDER).read_text(encoding='utf-8'))['developer_instructions']
        for text in (claude, codex):
            self.assertIn('git show origin/main:tickets/<ID>.md', text)
            self.assertIn('needs planning', text)
            self.assertIn('You never plan', text)
        planner = (ROOT / CLAUDE_AGENTS['planner']).read_text(encoding='utf-8')
        self.assertIn('You never build', planner)

    def test_agent_files_are_exactly_the_published_set(self):
        """AC-ENG-115-06, AC-ENG-126-06: exact allowlist and no other agent files."""
        named = {row['file'] for row in role_rows() if row['file']} | {OPENCODE_BUILDER}
        self.assertEqual(named, set(guard.PUBLIC_AGENT_DEFINITIONS))
        for relative in named:
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_no_personal_provider_ids_or_paths(self):
        """AC-ENG-115-09, AC-ENG-124-05 and AC-ENG-128-01: tracked files hold no provider-prefixed DeepSeek ID."""
        listed = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True)
        if listed.returncode:
            self.skipTest('not a Git checkout')
        suffixes = {'.md', '.toml', '.py', '.json', '.yml', '.yaml', '.txt', '.ts', '.tsx'}
        for relative in listed.stdout.decode().split('\0'):
            path = ROOT / relative
            if not relative or not path.is_file() or path.suffix not in suffixes:
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            # The board name is a tool/model label, not a provider model ID.
            self.assertEqual(provider_id_findings(text), [], relative)
        for relative in guard.PUBLIC_AGENT_DEFINITIONS:
            text = (ROOT / relative).read_text(encoding='utf-8')
            self.assertNotRegex(text, r'/(?:Users|home)/')
            self.assertEqual(guard.content_issues(text.encode(), relative), [], relative)

    def test_provider_id_scan_allows_only_the_board_name(self):
        """AC-ENG-128-02 and AC-ENG-128-03: board-name punctuation is allowed, real IDs are not."""
        board = 'opencode/' + 'deep' + 'seek-flash'
        ds = 'deep' + 'seek'
        for text in (
            f'- 2026-12-08 {board}: claimed X',
            f'built by {board}.',
            f'({board}), next',
            board,
            board + '\n',
            board.upper() + ':',
        ):
            with self.subTest(allowed=text):
                self.assertEqual(provider_id_findings(text), [])
        for text, expected in (
            (f'alt/{ds}-v4-flash', [f'alt/{ds}-v4-flash']),
            (f'{board}:free', [f'{board}:free']),
            (f'{board}-v2 and more', [f'{board}-v2']),
            (f'a/b/{ds}-chat:', [f'a/b/{ds}-chat']),
            ('open' + 'router/x/y:free', ['open' + 'router/x/y:free']),
        ):
            with self.subTest(reported=text):
                self.assertEqual(provider_id_findings(text), expected)

    def test_agent_files_stay_out_of_the_image_context(self):
        """AC-ENG-115-06, AC-ENG-126-06: source-only image excludes agent files."""
        with tempfile.TemporaryDirectory() as directory:
            manifest = docker_context.prepare_context(ROOT, Path(directory) / 'context')
        self.assertFalse(set(manifest['files']) & guard.PUBLIC_AGENT_DEFINITIONS)
        self.assertFalse(any(name.startswith(('.claude/', '.codex/', '.opencode/')) for name in manifest['files']))

    # ENG-120: rule texts that cut ticket-only pull requests. Whitespace is normalised
    # because the files wrap their lines.
    @staticmethod
    def flat(text: str) -> str:
        return ' '.join(text.split())

    @staticmethod
    def section(text: str, heading: str) -> str:
        return text.split(heading, 1)[1].split('\n## ', 1)[0]

    @staticmethod
    def bullet(text: str, start: str) -> str:
        """The bullet starting with `start`, including its wrapped continuation lines."""
        lines = text.splitlines()
        for index, line in enumerate(lines):
            if line.startswith(start):
                collected = [line]
                for follow in lines[index + 1:]:
                    if not follow.strip() or not follow.startswith((' ', '\t')):
                        break
                    collected.append(follow)
                return '\n'.join(collected)
        raise AssertionError('No bullet starting with ' + start)

    def test_builders_mark_done_in_their_last_commit(self):
        """AC-ENG-120-01: the quick start, the spec guide and both builder files."""
        quick = (ROOT / 'tickets/README.md').read_text(encoding='utf-8')
        quick = self.section(quick, '## Quick start for an agent')
        texts = {
            'quick start': quick,
            'spec guide': (ROOT / 'docs/spec-development.md').read_text(encoding='utf-8'),
            'claude builder': (ROOT / CLAUDE_AGENTS['builder']).read_text(encoding='utf-8'),
            'codex builder': tomllib.loads((ROOT / CODEX_BUILDER).read_text(encoding='utf-8'))['developer_instructions'],
        }
        for name, text in texts.items():
            flat = self.flat(text)
            with self.subTest(file=name):
                self.assertIn('`status: done`, `pr:`', flat)
                self.assertIn('repair round', flat)
                self.assertIn('`in_review` marks only a branch with repairs still outstanding', flat)

    def test_gate_a_goes_with_the_filing_or_plan_pull_request(self):
        """AC-ENG-120-03: no pull request of its own, and a planner may record the owner's Gate A."""
        for relative in ('docs/spec-development.md', 'tickets/README.md', CLAUDE_AGENTS['planner']):
            flat = self.flat((ROOT / relative).read_text(encoding='utf-8'))
            with self.subTest(file=relative):
                self.assertIn('pull request that files the ticket or carries its Build plan', flat)
                self.assertIn('quoting the owner', flat)

    def test_image_gate_names_only_the_ticket_only_exception(self):
        """AC-ENG-120-07: the image gate has one exception and the two documents say so."""
        agents = self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'), '## Verified commands')
        gate = self.section((ROOT / 'docs/development.md').read_text(encoding='utf-8'),
                            '## Pre-PR candidate image gate')
        for name, text in (('AGENTS.md', agents), ('docs/development.md', gate)):
            flat = self.flat(text)
            with self.subTest(file=name):
                self.assertIn('ticket-only', flat)
                self.assertIn('only exception', flat)

    def test_plan_then_build_keeps_the_invariants(self):
        """AC-ENG-127-01: the three documents state the kept rules and drop the old ban."""
        for relative in ('AGENTS.md', 'tickets/README.md', 'docs/spec-development.md'):
            text = self.flat((ROOT / relative).read_text(encoding='utf-8'))
            with self.subTest(file=relative):
                for phrase in KEEP_PHRASES:
                    self.assertIn(phrase, text)
                for phrase in REMOVED_PHRASES:
                    self.assertNotIn(phrase, text)

    def test_spec_and_role_routing_states_the_invariants(self):
        """AC-ENG-127-01: the routing section keeps K1 to K3 and the gated-section ban."""
        routing = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                         '## Spec and role routing'))
        for phrase in (*KEEP_PHRASES, 'never change gated sections on a build branch'):
            self.assertIn(phrase, routing)

    def test_models_and_roles_routes_the_first_builder_child(self):
        """AC-ENG-127-02: plan first, then the checks before the first builder child."""
        section = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                         '## Models and roles'))
        for phrase in ('`git show origin/main:tickets/<ID>.md`',
                       'python3 scripts/tickets.py spec <ID> --base origin/main',
                       'does not poll for the merge', 'new child session',
                       "none of the planner child's output beyond what is merged on `main`",
                       'ready-to-push', 'fresh context', "does none of a role's work",
                       'If a role agent or its model is missing, the session stops'):
            self.assertIn(phrase, section)

    def test_tracked_orchestrator_prompt_carries_the_loop(self):
        """AC-ENG-127-02 and AC-ENG-127-03: the tracked prompt once ENG-126 lands."""
        prompt = ROOT / '.opencode/agents/kurafolio/orchestrator.md'
        if not prompt.is_file():
            self.skipTest('tracked orchestrator prompt arrives with ENG-126')
        text = self.flat(prompt.read_text(encoding='utf-8'))
        for phrase in ('`git show origin/main:tickets/<ID>.md`',
                       'python3 scripts/tickets.py spec <ID> --base origin/main',
                       'does not poll for the merge', 'new child session',
                       "none of the planner child's output beyond what is merged on",
                       *LOOP_PHRASES):
            self.assertIn(phrase, text)

    def test_plan_gap_loop_in_agents_and_spec_guide(self):
        """AC-ENG-127-03: the amendment, its two classes, its marker and its bound."""
        agents = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                        '## Models and roles'))
        for phrase in (*LOOP_PHRASES, 'plan-gaps-during-a-build'):
            self.assertIn(phrase, agents)
        guide = (ROOT / 'docs/spec-development.md').read_text(encoding='utf-8')
        self.assertIn('## Plan gaps during a build', guide)
        section = self.flat(self.section(guide, '## Plan gaps during a build'))
        for phrase in (*LOOP_PHRASES,
                       'gated sections of the ticket file from `origin/main` unchanged',
                       'git status --porcelain', 'status: in_progress',
                       'accepted by the orchestrator', 'owner: "<the owner\'s words>"',
                       'independent review'):
            self.assertIn(phrase, section)

    def test_ticket_guide_names_the_amendment_and_the_decision_maker(self):
        """AC-ENG-127-04: the quick start, the section list and the Build plan bullet."""
        text = (ROOT / 'tickets/README.md').read_text(encoding='utf-8')
        decisions = self.flat(self.bullet(text, '- `## Decisions needed`'))
        self.assertIn('`precedent`', decisions)
        self.assertIn('routing session', decisions)
        build_plan = self.flat(self.bullet(text, '- **Build plan.**'))
        self.assertIn('planning-only amendment commit', build_plan)
        self.assertIn('plan-gaps-during-a-build', build_plan)

    def test_claude_role_files_describe_the_plan_gap_loop(self):
        """AC-ENG-127-04: the planner answers a gap; the builder resumes and merges."""
        planner = self.flat((ROOT / CLAUDE_AGENTS['planner']).read_text(encoding='utf-8'))
        for phrase in ('Plan amendment (round <N>)', 'planning-only commit',
                       '`precedent`', '`owner`', 'git status --porcelain',
                       'You never build'):
            self.assertIn(phrase, planner)
        self.assertNotIn('You never plan', planner)
        builder = self.flat((ROOT / CLAUDE_AGENTS['builder']).read_text(encoding='utf-8'))
        for phrase in ('commit all of your work', 're-read the ticket file',
                       'without waiting for a merge',
                       'gated sections of the ticket file from `origin/main` unchanged',
                       'You never plan'):
            self.assertIn(phrase, builder)

    def test_opencode_daily_use_describes_the_loop(self):
        """AC-ENG-127-05: continuing in the same session and the bounded loop."""
        guide = (ROOT / 'docs/agent-development.md').read_text(encoding='utf-8')
        section = self.flat(guide.split('## OpenCode orchestration', 1)[1].split('\n## ', 1)[0])
        for phrase in ('**Approve and build.**', '**Plan gap during a build.**',
                       'same orchestrator session', 'three rounds', 'not enforcement'):
            self.assertIn(phrase, section)

    def test_ac_eng_130_flash_builder_is_the_default(self):
        """AC-ENG-130-01, AC-ENG-130-02, AC-ENG-130-03, AC-ENG-130-04 and AC-ENG-130-05: flash-builder unless the owner names Sol."""
        f1 = "to `kurafolio/flash-builder` whatever the ticket's `agent_tier`, risk or Build plan"
        f2 = 'only when the owner names Sol in that request'
        f3 = ('never carries to a later request, takeover, resume or repair round '
              'unless the owner names Sol again')
        f4 = 'On 2026-12-20 (ENG-130)'
        f5 = 'until the orchestrator hands the pull request to the owner'
        f6 = "the sol-builder's configured effort"
        f7 = '`kurafolio/flash-builder` with the requested model'
        f8 = "a planner or reviewer request runs that role's child"
        removed = (
            'chosen by tier, ' + 'risk and how concrete the Build plan is',
            'for routine, ' + 'well-specified builds',
            'for frontier, high-' + 'risk or difficult builds',
            "from the ticket's tier, " + 'risk and Build plan',
            'routine, ' + 'well-specified Kurafolio ticket',
            'frontier, high-' + 'risk or difficult Kurafolio ticket',
        )
        _, body = opencode_markdown(OPENCODE_PREFIX + 'orchestrator.md')
        orchestrator = self.flat(body)
        for phrase in (f1, f2, f3, f5, f6, f7, f8):
            self.assertIn(phrase, orchestrator)
        for phrase in removed:
            self.assertNotIn(phrase, orchestrator)
        agents = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                        '## Models and roles'))
        for phrase in (f1, f2, f3, f4, f5, f7, f8):
            self.assertIn(phrase, agents)
        self.assertNotIn('chosen by tier, ' + 'risk and how concrete the Build plan is', agents)
        guide = self.flat(self.section((ROOT / 'docs/agent-development.md').read_text(encoding='utf-8'),
                                       '## OpenCode orchestration'))
        for phrase in (f1, f2, f3, f5, f6, f7, f8, 'with sol'):
            self.assertIn(phrase, guide)
        for phrase in removed:
            self.assertNotIn(phrase, guide)
        config = jsonc((ROOT / OPENCODE_CONFIG).read_text(encoding='utf-8'))
        sol = config['agents']['kurafolio/sol-builder']['description']
        flash = config['agents']['kurafolio/flash-builder']['description']
        self.assertIn('names Sol', sol)
        for description in (sol, flash):
            for word in ('frontier', 'high-risk', 'difficult', 'routine'):
                self.assertNotIn(word, description)

    def test_ac_eng_131_opus_5_6_roles(self):
        """AC-ENG-131-01, AC-ENG-131-02, AC-ENG-131-03, AC-ENG-131-04 and AC-ENG-131-06: Opus 5.6 roles."""
        rows = role_rows()
        opus_rows = [row for row in rows if row['model'] == 'claude-opus-5-6']
        self.assertEqual(len(opus_rows), 5)
        self.assertEqual(
            {(row['role'], row['tool']): (row['effort'], row['board']) for row in opus_rows},
            {
                ('Planner', 'Claude Code'): ('medium', 'claude-code/opus-5.6'),
                ('Reviewer', 'Claude Code'): ('medium', 'claude-code/opus-5.6'),
                ('Planner', 'OpenCode'): ('medium', 'opencode/opus-5.6'),
                ('Orchestrator', 'OpenCode'): ('medium', 'none; routes only'),
                ('Reviewer', 'OpenCode'): ('medium', 'opencode/opus-5.6'),
            },
        )
        builders = [row for row in rows if row['role'] == 'Builder']
        self.assertEqual(
            [(row['tool'], row['model'], row['effort'], row['board']) for row in builders],
            [
                ('Claude Code', 'claude-sonnet-5-5', 'medium', 'claude-code/sonnet-5.5'),
                ('Codex', 'gpt-6.2-sol', 'medium', 'codex/gpt-6.2-sol'),
                ('OpenCode', 'gpt-6.2-sol', 'medium', 'opencode/gpt-6.2-sol'),
                ('OpenCode', '', 'high', 'opencode/deepseek-flash'),
            ],
        )
        g1 = 'Claude Opus 5.6 (`claude-opus-5-6`)'
        g2 = 'configured: claude-opus-5-6, effort medium'
        g3 = 'On 2026-12-21 (ENG-131)'
        g4 = 'child sessions on Claude Opus 5.6'
        legacy_name = 'Opus ' + '5.5'
        agents = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                        '## Models and roles'))
        for phrase in (g1, g3, g4, 'claude-code/opus-5.6'):
            self.assertIn(phrase, agents)
        self.assertNotIn(legacy_name, agents)
        for relative in ('planner', 'reviewer'):
            path = CLAUDE_AGENTS[relative]
            fields = frontmatter(path)
            self.assertEqual(fields['model'], 'claude-opus-5-6')
            self.assertEqual(fields['effort'], 'medium')
            body = self.flat((ROOT / path).read_text(encoding='utf-8').split('---\n', 2)[2])
            self.assertIn(g2, body)
            self.assertEqual(body.count('Claude Opus 5.6'), 2)
            self.assertNotIn(legacy_name, body)
            if relative == 'planner':
                self.assertIn('claude-code/opus-5.6', body)
        for name in ('planner', 'orchestrator', 'reviewer'):
            _, body = opencode_markdown(OPENCODE_PREFIX + name + '.md')
            flat = self.flat(body)
            self.assertIn(g2, flat)
            self.assertNotIn(legacy_name, flat)
            if name == 'orchestrator':
                self.assertIn(g2 + '; role: orchestrator', flat)
            else:
                self.assertIn('opencode/opus-5.6', flat)
        old_models = 'claude-' + 'opus-5-5' + '|opus-' + '5' + r'\.' + '5'
        search = subprocess.run(
            ['git', '-C', str(ROOT), 'grep', '-n', '-E', old_models, '--', ':!tickets/'],
            capture_output=True, text=True)
        self.assertEqual(search.returncode, 1, search.stdout + search.stderr)
        self.assertEqual(search.stdout, '')

    def test_claude_code_routing_matches_the_plan_gap_loop(self):
        """AC-ENG-127-06: the Claude Code bullet routes the loop; Codex is unchanged."""
        text = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        claude = self.flat(text.split('**Claude Code.**', 1)[1].split('**Codex.**', 1)[0])
        for phrase in ('starts a new `builder` subagent that continues the same claim from the Handoff',
                       'the same routing session may start the `builder` agent for that ticket'):
            self.assertIn(phrase, claude)
        codex = self.flat(text.split('**Codex.**', 1)[1].split('**OpenCode.**', 1)[0])
        self.assertEqual(codex, CODEX_BULLET_ON_MAIN)

    def test_ac_eng_135_01_02_planner_worktree_rule(self):
        """AC-ENG-135-01, AC-ENG-135-02: both planners state the path, the collision rule and the gap exception."""
        opencode = (ROOT / OPENCODE_PREFIX / 'planner.md').read_text(encoding='utf-8')
        claude = (ROOT / CLAUDE_AGENTS['planner']).read_text(encoding='utf-8')
        start = '- Create your planning worktree'
        opencode_bullet = self.flat(self.bullet(opencode, start))
        claude_bullet = self.flat(self.bullet(claude, start))
        self.assertEqual(opencode_bullet, claude_bullet)
        for phrase in ('`work/worktrees/plan-<id>`', 'in the primary checkout',
                       'lowercase', "first ticket's ID", 'otherwise stop and report',
                       'Never remove an existing worktree', "the ticket's own worktree"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, opencode_bullet)

    def test_ac_eng_135_03_docs_name_planning_worktree_path(self):
        """AC-ENG-135-03: the ticket guide and spec guide name the path and the cleanup window."""
        readme = (ROOT / 'tickets/README.md').read_text(encoding='utf-8')
        guide = (ROOT / 'docs/spec-development.md').read_text(encoding='utf-8')
        texts = {
            'tickets/README.md Build plan bullet': self.flat(self.bullet(readme, '- **Build plan.**')),
            'tickets/README.md Script reference': self.flat(self.section(readme, '## Script reference')),
            'docs/spec-development.md The ticket is the spec': self.flat(
                self.section(guide, '## The ticket is the spec')),
        }
        for name, text in texts.items():
            with self.subTest(file=name):
                self.assertIn('`work/worktrees/plan-<id>`', text)
        self.assertIn('edits the same lines', texts['tickets/README.md Script reference'])


if __name__ == '__main__':
    unittest.main()
