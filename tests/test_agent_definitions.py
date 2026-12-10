"""Static checks of the published role agent files against AGENTS.md (ENG-115).

These tests prove the files say what the role table says. They cannot prove that a
fresh Claude Code or Codex session loads them; that evidence is recorded in the PR.
"""
from __future__ import annotations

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
        if len(cells) == 6 and cells[0] in {'Planner', 'Builder', 'Reviewer'}:
            role, tool, model, effort, agent_file, board = cells
            model_id = re.search(r'`([^`]+)`', model)
            rows.append({
                'role': role,
                'tool': tool,
                'model': model_id.group(1) if model_id else '',
                'effort': effort,
                'file': agent_file.strip('`') if agent_file.startswith('`') else '',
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


class AgentDefinitionTests(unittest.TestCase):
    def test_role_table_names_every_role_and_tool(self):
        """AC-ENG-115-01: the table holds the owner's roles, models and effort."""
        rows = role_table()
        self.assertEqual(set(rows), {('Planner', 'Claude Code'), ('Builder', 'Claude Code'),
                                     ('Builder', 'Codex'), ('Reviewer', 'Claude Code')})
        self.assertEqual(rows[('Planner', 'Claude Code')]['model'], 'claude-opus-5-5')
        self.assertEqual(rows[('Planner', 'Claude Code')]['effort'], 'medium')
        self.assertEqual(rows[('Builder', 'Claude Code')]['model'], 'claude-sonnet-5-5')
        self.assertEqual(rows[('Builder', 'Claude Code')]['effort'], 'medium')
        self.assertEqual(rows[('Builder', 'Codex')]['model'], 'gpt-6.2-sol')
        self.assertEqual(rows[('Builder', 'Codex')]['effort'], 'medium')
        self.assertEqual(rows[('Reviewer', 'Claude Code')]['model'], 'claude-opus-5-5')
        self.assertEqual(rows[('Reviewer', 'Claude Code')]['effort'], 'medium')

    def test_role_table_routes_every_opencode_role(self):
        """AC-ENG-124-01 and AC-ENG-124-06: OpenCode rows, with no tracked agent file."""
        opencode = [(row['role'], row['model'], row['effort'], row['board'], row['file'])
                    for row in role_rows() if row['tool'] == 'OpenCode']
        self.assertEqual(opencode, [
            ('Planner', 'claude-opus-5-5', 'medium', 'opencode/opus-5.5', ''),
            ('Builder', 'gpt-6.2-sol', 'medium', 'opencode/gpt-6.2-sol', ''),
            # DeepSeek Flash names no model ID: provider references stay private.
            ('Builder', '', 'high', 'opencode/deepseek-flash', ''),
            ('Reviewer', 'claude-opus-5-5', 'medium', 'opencode/opus-5.5', ''),
        ])
        self.assertEqual(len(role_rows()), 8)

    def test_opencode_routing_keeps_the_gates(self):
        """AC-ENG-124-02, AC-ENG-124-03 and AC-ENG-124-04: routing, Reviews rule, daily use."""
        agents = self.flat(self.section((ROOT / 'AGENTS.md').read_text(encoding='utf-8'),
                                        '## Models and roles'))
        for phrase in ('starts the `orchestrator` agent', 'does none of a role\'s work',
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
        """AC-ENG-115-06: the guard's allowlist is the four files the table names."""
        rows = role_table()
        named = {row['file'] for row in rows.values() if row['file']}
        self.assertEqual(named, set(guard.PUBLIC_AGENT_DEFINITIONS))
        for relative in named:
            self.assertTrue((ROOT / relative).is_file(), relative)

    def test_no_personal_provider_ids_or_paths(self):
        """AC-ENG-115-09 and AC-ENG-124-05: tracked files hold no provider-prefixed DeepSeek ID."""
        listed = subprocess.run(['git', '-C', str(ROOT), 'ls-files', '-z'], capture_output=True)
        if listed.returncode:
            self.skipTest('not a Git checkout')
        # A provider-qualified ID: a provider prefix before the DeepSeek model name, or
        # any OpenRouter route. Built from parts so this file does not match itself.
        provider_id = re.compile(r'[A-Za-z0-9_.-]+/(?:[A-Za-z0-9_.-]+/)*deepseek[A-Za-z0-9_.:-]*'
                                 r'|\bopen' + r'router/[A-Za-z0-9_./:-]+', re.I)
        suffixes = {'.md', '.toml', '.py', '.json', '.yml', '.yaml', '.txt', '.ts', '.tsx'}
        for relative in listed.stdout.decode().split('\0'):
            path = ROOT / relative
            if not relative or not path.is_file() or path.suffix not in suffixes:
                continue
            text = path.read_text(encoding='utf-8', errors='replace')
            for match in provider_id.finditer(text):
                # The board name is a tool/model label, not a provider model ID.
                self.assertEqual(match.group(0).lower(), 'opencode/deepseek-flash', relative)
        for relative in guard.PUBLIC_AGENT_DEFINITIONS:
            text = (ROOT / relative).read_text(encoding='utf-8')
            self.assertNotRegex(text, r'/(?:Users|home)/')
            self.assertEqual(guard.content_issues(text.encode(), relative), [], relative)

    def test_agent_files_stay_out_of_the_image_context(self):
        """AC-ENG-115-06: publishing the files does not add them to the source-only image."""
        with tempfile.TemporaryDirectory() as directory:
            manifest = docker_context.prepare_context(ROOT, Path(directory) / 'context')
        self.assertFalse(set(manifest['files']) & guard.PUBLIC_AGENT_DEFINITIONS)
        self.assertFalse(any(name.startswith(('.claude/', '.codex/')) for name in manifest['files']))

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

    def test_claude_code_routing_matches_the_plan_gap_loop(self):
        """AC-ENG-127-06: the Claude Code bullet routes the loop; Codex is unchanged."""
        text = (ROOT / 'AGENTS.md').read_text(encoding='utf-8')
        claude = self.flat(text.split('**Claude Code.**', 1)[1].split('**Codex.**', 1)[0])
        for phrase in ('starts a new `builder` subagent that continues the same claim from the Handoff',
                       'the same routing session may start the `builder` agent for that ticket'):
            self.assertIn(phrase, claude)
        codex = self.flat(text.split('**Codex.**', 1)[1].split('**OpenCode.**', 1)[0])
        self.assertEqual(codex, CODEX_BULLET_ON_MAIN)


if __name__ == '__main__':
    unittest.main()
