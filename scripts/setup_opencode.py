"""Propose or check private OpenCode role bindings without managing credentials."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


TIMEOUT = 60
ROOT = Path(__file__).resolve().parents[1]
AGENT_ID = re.compile(r'kurafolio/[a-z][a-z-]*')
MODEL = re.compile(r'[A-Za-z0-9_.-]+/[^\s#]+')
HOSTED_PROVIDER = 'opencode'
RELOAD_HINT = ('If you changed bindings while OpenCode was running, run `opencode reload` '
               'or restart OpenCode, then run --check again.')
APPLY_HINT = ('Bindings written and verified in a fresh OpenCode process. '
              'Run `opencode reload` or restart OpenCode, then run --check.')


@dataclass(frozen=True)
class Role:
    agent_id: str
    role: str
    table_model: str
    effort: str
    board: str


@dataclass(frozen=True)
class Resolved:
    model: str | None
    variant: str | None
    mode: str
    hidden: bool


@dataclass(frozen=True)
class Confirmation:
    model: str
    table_model: str


@dataclass(frozen=True)
class Finding:
    code: str
    agent_id: str
    detail: str


@dataclass(frozen=True)
class Proposal:
    exact: list[str]
    loose: list[str]
    hosted: list[str]


def normalize(name: str) -> tuple[str, ...]:
    return tuple(token for token in re.split(r'[/._ -]+', name.lower()) if token)


def parse_roles(agents_md: str) -> list[Role]:
    section = re.search(r'^## Models and roles\n(.*?)(?=^## |\Z)', agents_md, re.M | re.S)
    if not section:
        raise ValueError('AGENTS.md has no Models and roles section')
    roles = []
    seen = set()
    for line in section[1].splitlines():
        cells = [cell.strip() for cell in line.strip().strip('|').split('|')]
        if len(cells) < 2 or cells[1] != 'OpenCode':
            continue
        if len(cells) != 6 or not all(cells):
            raise ValueError('Invalid OpenCode role row in AGENTS.md')
        role, _, model, effort, agent, board = cells
        matches = [token for token in re.findall(r'`([^`]+)`', agent)
                   if AGENT_ID.fullmatch(token)]
        if len(matches) != 1 or matches[0] in seen:
            raise ValueError('Missing or duplicate OpenCode agent ID in AGENTS.md')
        model_id = re.search(r'`([^`]+)`', model)
        roles.append(Role(matches[0], role,
                          model_id[1] if model_id else '-'.join(normalize(model)),
                          effort.strip('`'), board.strip('`')))
        seen.add(matches[0])
    if not roles:
        raise ValueError('AGENTS.md has no OpenCode roles')
    return roles


def parse_agents(debug_json: str) -> dict[str, Resolved]:
    entries = json.loads(debug_json)
    if not isinstance(entries, list):
        raise ValueError('Expected an array from opencode debug agents')
    agents = {}
    for entry in entries:
        agent_id = entry.get('id') if isinstance(entry, dict) else None
        if not isinstance(agent_id, str) or not agent_id.startswith('kurafolio/'):
            continue
        if (not isinstance(entry.get('mode'), str)
                or type(entry.get('hidden')) is not bool or agent_id in agents):
            raise ValueError('Invalid agent from opencode debug agents')
        model, variant = None, None
        if 'model' in entry:
            binding = entry['model']
            if not isinstance(binding, dict) or not all(
                isinstance(binding.get(key), str) and binding[key] for key in ('id', 'providerID')
            ):
                raise ValueError('Invalid model from opencode debug agents')
            model = f"{binding['providerID']}/{binding['id']}"
            variant = binding.get('variant')
            if variant is not None and not isinstance(variant, str):
                raise ValueError('Invalid variant from opencode debug agents')
        agents[agent_id] = Resolved(model, variant, entry['mode'], entry['hidden'])
    return agents


def parse_catalog(text: str) -> set[str]:
    entries = {line.strip() for line in text.splitlines() if line.strip()}
    if any(not MODEL.fullmatch(entry) for entry in entries):
        raise ValueError('Expected one provider/model per line from opencode models')
    return entries


def read_confirmations(config_dir: Path) -> dict[str, Confirmation]:
    try:
        record = json.loads((config_dir / 'kurafolio-roles.json').read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}
    if (not isinstance(record, dict) or type(record.get('version')) is not int
            or record['version'] != 1 or not isinstance(record.get('confirmed'), dict)):
        raise ValueError('Malformed kurafolio-roles.json')
    confirmations = {}
    for agent_id, value in record['confirmed'].items():
        if (not AGENT_ID.fullmatch(agent_id) or not isinstance(value, dict)
                or set(value) != {'model', 'table_model'}
                or not isinstance(value['model'], str) or not MODEL.fullmatch(value['model'])
                or not isinstance(value['table_model'], str) or not value['table_model']):
            raise ValueError('Malformed confirmation in kurafolio-roles.json')
        confirmations[agent_id] = Confirmation(**value)
    return confirmations


def exact_match(role: Role, model: str) -> bool:
    return normalize(model.partition('/')[2]) == normalize(role.table_model)


def valid_binding(text: str) -> bool:
    lines = text.strip().splitlines()
    if len(lines) != 5 or lines[0] != '---' or lines[-1] != '---':
        return False
    fields = {}
    for line in lines[1:-1]:
        key, sep, value = line.partition(':')
        if not sep or key not in {'model', 'mode', 'hidden'} or key in fields:
            return False
        fields[key] = value.strip()
    model, sep, effort = fields.get('model', '').rpartition('#')
    return (fields.get('mode') == 'subagent' and fields.get('hidden') == 'true'
            and bool(MODEL.fullmatch(model) and sep and re.fullmatch(r'[\w-]+', effort)))


def check(roles: list[Role], resolved: dict[str, Resolved], catalog: set[str],
          confirmations: dict[str, Confirmation], bindings: dict[str, str]) -> list[Finding]:
    findings = []
    for role in roles:
        agent_id = role.agent_id
        agent = resolved.get(agent_id)
        if agent is None:
            findings.append(Finding('missing-agent', agent_id, 'Role agent not found'))
            continue
        mode = 'primary' if agent_id == 'kurafolio/orchestrator' else 'subagent'
        if agent.mode != mode or agent.hidden:
            findings.append(Finding('mode-mismatch', agent_id,
                                    f'mode={agent.mode}, hidden={agent.hidden}; expected visible {mode}'))
        if agent.model is None:
            findings.append(Finding('unbound-model', agent_id, 'No bound model'))
            continue
        if agent.model not in catalog:
            findings.append(Finding('unknown-model', agent_id, f'{agent.model} not in model catalog'))
        if agent.variant != role.effort:
            findings.append(Finding('effort-mismatch', agent_id,
                                    f'{agent.variant or "absent"}, expected {role.effort}'))
        if (not exact_match(role, agent.model)
                and confirmations.get(agent_id) != Confirmation(agent.model, role.table_model)):
            findings.append(Finding('unconfirmed-model', agent_id,
                                    f'{agent.model} not confirmed as {role.table_model}'))
    role_ids = {role.agent_id for role in roles}
    for stem, text in sorted(bindings.items()):
        agent_id = f'kurafolio/{stem}'
        if agent_id not in role_ids:
            findings.append(Finding('stray-binding', agent_id, 'Binding has no corresponding role'))
        if not valid_binding(text):
            findings.append(Finding('binding-content', agent_id,
                                    'Expected only model, mode: subagent and hidden: true'))
    return findings


def propose(roles: list[Role], catalog: set[str]) -> dict[str, Proposal]:
    proposals = {}
    for role in roles:
        key = normalize(role.table_model)
        exact, loose, hosted = [], [], []
        for model in sorted(catalog):
            provider, _, name = model.partition('/')
            tokens = normalize(name)
            is_exact = tokens == key
            remaining = iter(tokens)
            if not is_exact and not all(token in remaining for token in key):
                continue
            if provider == HOSTED_PROVIDER:
                hosted.append(model)
            elif is_exact:
                exact.append(model)
            else:
                loose.append(model)
        proposals[role.agent_id] = Proposal(exact, loose, hosted)
    return proposals


def run(repo: Path, *command: str) -> str:
    return subprocess.run(command, cwd=repo, capture_output=True, text=True, check=True,
                          timeout=TIMEOUT).stdout


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode='w', encoding='utf-8',
                                     delete=False) as temporary:
        source = Path(temporary.name)
        try:
            temporary.write(text)
            temporary.close()
            os.replace(source, path)
        finally:
            source.unlink(missing_ok=True)


def apply_bindings(repo: Path, config: Path, roles: list[Role], catalog: set[str],
                   confirmations: dict[str, Confirmation], arguments: list[str]) -> None:
    lookup = {role.agent_id: role for role in roles}
    selected = {}
    for argument in arguments:
        key, sep, model = argument.partition('=')
        agent_id = key if '/' in key else f'kurafolio/{key}'
        if not sep or agent_id not in lookup or agent_id in selected or model not in catalog:
            raise ValueError('Expected a distinct known role and a catalog model in each --apply argument')
        selected[agent_id] = model
    worktrees = run(repo, 'git', '-C', str(repo), 'worktree', 'list', '--porcelain', '-z')
    roots = {repo, *(Path(line[9:]).resolve() for line in worktrees.split('\0')
                     if line.startswith('worktree '))}
    binding_dir = config / 'agents' / 'kurafolio'
    for target in (config, binding_dir, *(binding_dir / f'{key.split("/")[1]}.md' for key in selected),
                   config / 'kurafolio-roles.json'):
        if any(target.resolve().is_relative_to(root) for root in roots):
            raise ValueError('Refusing an --apply target inside the repository or a worktree')
    changed = False
    for agent_id, model in selected.items():
        role = lookup[agent_id]
        name = agent_id.split('/')[1]
        atomic_write(binding_dir / f'{name}.md',
                     f'---\nmodel: {model}#{role.effort}\nmode: subagent\nhidden: true\n---\n')
        if not exact_match(role, model):
            confirmations[agent_id] = Confirmation(model, role.table_model)
            changed = True
        elif agent_id in confirmations:
            del confirmations[agent_id]
            changed = True
    if changed:
        atomic_write(config / 'kurafolio-roles.json', json.dumps({
            'version': 1, 'confirmed': {key: asdict(value) for key, value in confirmations.items()},
        }, indent=2, sort_keys=True) + '\n')


def inspect(repo: Path, command: tuple[str, ...], config: Path, roles: list[Role],
            catalog: set[str], confirmations: dict[str, Confirmation]) -> list[Finding]:
    resolved = parse_agents(run(repo, *command, 'debug', 'agents'))
    bindings = {path.stem: path.read_text(encoding='utf-8')
                for path in (config / 'agents' / 'kurafolio').glob('*.md')}
    return check(roles, resolved, catalog, confirmations, bindings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--check', action='store_true')
    action.add_argument('--init', action='store_true')
    parser.add_argument('--apply', nargs='+', metavar='ROLE=PROVIDER/MODEL')
    parser.add_argument('--opencode', default='opencode')
    parser.add_argument('--config-dir', type=Path)
    parser.add_argument('--repo', type=Path, default=ROOT)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if args.apply and not args.init:
        parser.error('--apply requires --init')
    try:
        repo = args.repo.resolve()
        roles = parse_roles((repo / 'AGENTS.md').read_text(encoding='utf-8'))
        config = args.config_dir
        if config is None:
            path = run(repo, args.opencode, 'debug', 'paths', 'config').strip()
            if not Path(path).is_absolute() or '\n' in path:
                raise ValueError('Expected an absolute path from opencode debug paths config')
            config = Path(path)
        config = config.resolve()
        command = (args.opencode, '--standalone') if args.apply else (args.opencode,)
        catalog = parse_catalog(run(repo, *command, 'models'))
        confirmations = read_confirmations(config)
        if args.apply:
            apply_bindings(repo, config, roles, catalog, confirmations, args.apply)
            catalog = parse_catalog(run(repo, *command, 'models'))
        findings = inspect(repo, command, config, roles, catalog, confirmations)
        proposals = {}
        if args.init and not args.apply:
            needs_binding = {finding.agent_id for finding in findings}
            for agent_id, proposal in propose(roles, catalog).items():
                if agent_id not in needs_binding:
                    continue
                if len(proposal.exact) == 1:
                    label, candidates = 'proposed', proposal.exact
                elif not proposal.exact and len(proposal.loose) == 1:
                    label, candidates = 'proposed, needs your confirmation', proposal.loose
                else:
                    label, candidates = 'no unique match', proposal.exact + proposal.loose
                proposals[agent_id] = {'status': label, 'candidates': candidates, 'hosted': proposal.hosted}
        hint = RELOAD_HINT if args.check and findings else APPLY_HINT if args.apply and not findings else None
        if args.json:
            report = {'findings': [asdict(item) for item in findings], 'proposals': proposals}
            if hint:
                report['message'] = hint
            print(json.dumps(report))
        else:
            for agent_id, proposal in proposals.items():
                candidates = ', '.join(proposal['candidates']) or '(none)'
                print(f"{agent_id}: {proposal['status']}: {candidates}")
                if proposal['hosted']:
                    hosted = ', '.join(proposal['hosted'])
                    print(f'  hosted by OpenCode (prompts leave this machine), not proposed: {hosted}')
            for item in findings:
                print(f'{item.code} {item.agent_id}: {item.detail}')
            if hint:
                print(hint)
            elif not findings:
                print('OpenCode role check passed.')
        return int(bool(findings))
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        detail = str(exc)
        if isinstance(exc, json.JSONDecodeError):
            detail = 'Could not parse JSON from OpenCode or the confirmation file'
        if args.json:
            print(json.dumps({'error': detail}))
        else:
            print(f'OpenCode setup error: {detail}')
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
