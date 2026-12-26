"""PR candidate failure/privacy gates use a disposable Git tree and fake Docker."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import check_pr_image as candidate
from docker_context import FIXED


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for name in FIXED:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        (self.root / '.gitignore').write_text('/work/\n/private/\n/data/\n')
        source = self.root / 'src/kurafolio'
        source.mkdir(parents=True)
        (source / '__init__.py').write_text('"""Synthetic candidate."""\n')
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Synthetic')
        self.git('config', 'user.email', 'example@users.noreply.github.com')
        self.git('add', '.')
        self.git('commit', '-m', 'Synthetic candidate')
        self.calls = []

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True).strip()

    def fake_docker(self, args, output, **kwargs):
        self.calls.append(args)
        if args[1] == 'build':
            self.labels = dict(value.split('=', 1) for i, value in enumerate(args) if args[i-1] == '--label')
        if args[1:3] == ['image', 'inspect']:
            return json.dumps([{'Id': 'sha256:'+'a'*64, 'Config': {'User': '10001:10001', 'Labels': self.labels}}])
        if args[1] == 'run':
            return json.dumps({'health': True, 'browser_assets': True, 'anonymous_api_401': True,
                               'worker_once': True, 'architecture': 'synthetic'})
        return ''

    def execute(self, runner=None):
        # Actual Docker is never invoked by unit tests, including cleanup.
        real_run = subprocess.run
        def isolated_run(args, **kwargs):
            if args[0] == 'docker':
                self.assertEqual(args[1:3], ['rm', '--force'])
                return subprocess.CompletedProcess(args, 0)
            return real_run(args, **kwargs)
        with mock.patch.object(candidate, 'run', side_effect=runner or self.fake_docker), mock.patch.object(candidate.subprocess, 'run', side_effect=isolated_run):
            return candidate.check(self.root)

    def test_candidate_receipt_matches_commit_and_has_no_host_mounts_or_ports(self):
        for name in ('data/holdings.csv', 'private/notes.md', 'AGENTS.override.md'):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('Synthetic private evidence')
        # A normal checkout ignores the private override too.
        with (self.root / '.git/info/exclude').open('a') as f:
            f.write('\nAGENTS.override.md\n')
        receipt = self.execute()
        self.assertEqual(receipt['head'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(json.loads((self.root / receipt['receipt']).read_text()), receipt)
        runtime = next(c for c in self.calls if c[1] == 'run')
        self.assertIn('none', runtime)
        self.assertIn('--read-only', runtime)
        self.assertNotIn('--publish', runtime)
        self.assertNotIn('--volume', runtime)
        self.assertNotIn('--mount', runtime)
        self.assertIn(receipt['image_id'], runtime)
        context = self.root / receipt['receipt'].replace('receipt.json', 'context')
        self.assertFalse((context / 'data').exists())
        self.assertFalse((context / 'private').exists())
        self.assertFalse((context / 'AGENTS.override.md').exists())
        self.assertEqual(sum(c[1]=='build' for c in self.calls), 1)

    def test_dirty_tracked_tree_stops_before_build(self):
        (self.root / 'LICENSE').write_text('Changed synthetic file')
        with self.assertRaisesRegex(ValueError, 'Commit reviewed'):
            self.execute()
        self.assertFalse(self.calls)

    def test_untracked_image_source_stops_before_docker(self):
        (self.root / 'src/kurafolio/unreviewed.py').write_text('# Synthetic extra\n')
        with self.assertRaisesRegex(ValueError, 'uncommitted'):
            self.execute()
        self.assertFalse(self.calls)

    def test_build_and_smoke_failure_never_write_success_receipt(self):
        for phase in ('build', 'run'):
            def failed(args, output, **kwargs):
                if args[1] == phase:
                    raise RuntimeError('Synthetic build/runtime failure')
                return self.fake_docker(args, output, **kwargs)
            with self.assertRaises(RuntimeError):
                self.execute(failed)
        self.assertFalse(list((self.root / 'work').rglob('receipt.json')))

    def test_source_change_during_build_invalidates_success(self):
        def changed(args, output, **kwargs):
            value = self.fake_docker(args, output, **kwargs)
            if args[1] == 'run':
                (self.root / 'LICENSE').write_text('Different synthetic source')
            return value
        with self.assertRaisesRegex(ValueError, 'Commit reviewed'):
            self.execute(changed)
        self.assertFalse(list((self.root / 'work').rglob('receipt.json')))

    def test_root_image_identity_or_missing_smoke_evidence_is_rejected(self):
        for broken in ('user', 'smoke'):
            def invalid(args, output, **kwargs):
                value = self.fake_docker(args, output, **kwargs)
                if broken == 'user' and args[1:3] == ['image', 'inspect']:
                    metadata = json.loads(value); metadata[0]['Config']['User'] = '0:0'
                    return json.dumps(metadata)
                if broken == 'smoke' and args[1] == 'run':
                    return '{}'
                return value
            with self.assertRaises(ValueError):
                self.execute(invalid)
        self.assertFalse(list((self.root / 'work').rglob('receipt.json')))

    def test_evidence_symlink_is_rejected(self):
        target = self.root / 'outside'; target.mkdir()
        (self.root / 'work').symlink_to(target, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'symlinks'):
            self.execute()
        self.assertFalse(list(target.iterdir()))


    # AC-ENG-120-06: a ticket-only diff against origin/main needs no image.
    def commit_files(self, files):
        for name, text in files.items():
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.git('add', '-A')
        self.git('commit', '-m', 'Synthetic change')

    def based_on_main(self, files=None):
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        if files:
            self.commit_files(files)

    def test_ticket_only_diff_skips_the_build(self):
        """AC-ENG-120-06."""
        self.based_on_main({'tickets/ENG-001.md': 'Synthetic ticket\n'})
        result = self.execute()
        self.assertEqual(result['status'], 'skipped')
        self.assertEqual(result['base'], 'origin/main')
        self.assertEqual(result['changed_paths'], ['tickets/ENG-001.md'])
        self.assertIn('tickets/', result['reason'])
        self.assertFalse(self.calls)
        self.assertFalse((self.root / 'work/pr-images').exists())

    def test_a_non_ticket_path_still_builds(self):
        """AC-ENG-120-06."""
        self.based_on_main({'tickets/ENG-001.md': 'Synthetic ticket\n', 'LICENSE': 'Changed synthetic file\n'})
        receipt = self.execute()
        self.assertEqual(receipt['status'], 'passed')
        self.assertEqual(sum(c[1] == 'build' for c in self.calls), 1)

    def test_empty_diff_still_builds(self):
        """AC-ENG-120-06."""
        self.based_on_main()
        self.assertEqual(self.execute()['status'], 'passed')
        self.assertEqual(sum(c[1] == 'build' for c in self.calls), 1)

    def test_missing_origin_main_still_builds(self):
        """AC-ENG-120-06."""
        self.commit_files({'tickets/ENG-001.md': 'Synthetic ticket\n'})
        self.assertEqual(self.execute()['status'], 'passed')

    def test_dirty_tree_still_stops_before_the_ticket_only_check(self):
        """AC-ENG-120-06."""
        self.based_on_main({'tickets/ENG-001.md': 'Synthetic ticket\n'})
        (self.root / 'LICENSE').write_text('Uncommitted synthetic change')
        with self.assertRaisesRegex(ValueError, 'Commit reviewed'):
            self.execute()
        self.assertFalse(self.calls)

    def test_main_prints_the_reason_and_exits_zero(self):
        """AC-ENG-120-06."""
        self.based_on_main({'tickets/ENG-001.md': 'Synthetic ticket\n'})
        out = io.StringIO()
        with mock.patch.object(sys, 'argv', ['check_pr_image.py', '--root', str(self.root)]), \
                contextlib.redirect_stdout(out):
            self.assertEqual(candidate.main(), 0)
        self.assertIn('Ticket-only diff against origin/main', out.getvalue())


class BuildLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for name in FIXED:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        (self.root / '.gitignore').write_text('/work/\n/private/\n/data/\n')
        source = self.root / 'src/kurafolio'
        source.mkdir(parents=True)
        (source / '__init__.py').write_text('"""Synthetic candidate."""\n')
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Synthetic')
        self.git('config', 'user.email', 'example@users.noreply.github.com')
        self.git('add', '.')
        self.git('commit', '-m', 'Synthetic candidate')
        self.calls = []
        self.bin = tempfile.TemporaryDirectory()
        self.addCleanup(self.bin.cleanup)
        self.bin_dir = Path(self.bin.name)

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.root), *args], text=True).strip()

    def fake_docker(self, args, output, **kwargs):
        self.calls.append(args)
        if args[1] == 'build':
            self.labels = dict(value.split('=', 1) for i, value in enumerate(args) if args[i-1] == '--label')
        if args[1:3] == ['image', 'inspect']:
            return json.dumps([{'Id': 'sha256:'+'a'*64, 'Config': {'User': '10001:10001', 'Labels': self.labels}}])
        if args[1] == 'run':
            return json.dumps({'health': True, 'browser_assets': True, 'anonymous_api_401': True,
                               'worker_once': True, 'architecture': 'synthetic'})
        return ''

    def install_docker(self, build_body):
        script = self.bin_dir / 'docker'
        script.write_text('#!/bin/sh\nif [ "$1" = "build" ]; then\n' + build_body + '\nfi\nexit 0\n')
        script.chmod(0o755)

    def run_main(self, *args):
        out, err = io.StringIO(), io.StringIO()
        argv = ['check_pr_image.py', '--root', str(self.root), *args]
        with mock.patch.object(sys, 'argv', argv), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = candidate.main()
        return code, out.getvalue(), err.getvalue()

    def execute_main(self, *args, runner=None):
        # Actual Docker is never invoked by unit tests, including cleanup.
        real_run = subprocess.run
        def isolated_run(command, **kwargs):
            if command[0] == 'docker':
                self.assertEqual(command[1:3], ['rm', '--force'])
                return subprocess.CompletedProcess(command, 0)
            return real_run(command, **kwargs)
        with mock.patch.object(candidate, 'run', side_effect=runner or self.fake_docker), \
                mock.patch.object(candidate.subprocess, 'run', side_effect=isolated_run):
            return self.run_main(*args)

    def test_ci_steps_pass_a_300_second_build_limit(self):
        """AC-ENG-134-01: the three candidate image steps share one explicit limit."""
        commands = [line.strip() for line in
                    (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8').splitlines()
                    if 'check_pr_image.py' in line]
        expected = 'python scripts/check_pr_image.py --build-timeout 300 > work/pr-image.json'
        self.assertEqual(commands, [expected] * 3)

    def test_hanging_build_stops_at_its_limit_and_shows_output_on_stderr(self):
        """AC-ENG-134-02."""
        self.install_docker('  echo "Synthetic build step"\n  exec sleep 30')
        environment = dict(os.environ)
        environment['PATH'] = str(self.bin_dir) + os.pathsep + environment['PATH']
        started = time.monotonic()
        with mock.patch.dict(os.environ, environment):
            code, out, err = self.run_main('--build-timeout', '3')
        elapsed = time.monotonic() - started
        self.assertEqual(code, 2)
        self.assertLess(elapsed, 20)
        self.assertIn('Synthetic build step', err)
        self.assertIn('3-second limit', err)
        self.assertEqual(out, '')
        self.assertFalse(list((self.root / 'work').rglob('receipt.json')))

    def test_failing_build_shows_output_on_stderr(self):
        """AC-ENG-134-03."""
        self.install_docker('  echo "Synthetic build step"\n  exit 1')
        environment = dict(os.environ)
        environment['PATH'] = str(self.bin_dir) + os.pathsep + environment['PATH']
        with mock.patch.dict(os.environ, environment):
            code, out, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn('Synthetic build step', err)
        self.assertIn('Candidate check failed', err)
        self.assertEqual(out, '')
        self.assertFalse(list((self.root / 'work').rglob('receipt.json')))

    def test_build_timeout_defaults_and_leaves_other_limits_alone(self):
        """AC-ENG-134-04: 1800 seconds by default and 300 when passed explicitly."""
        recorded = []
        def recorder(args, output, **kwargs):
            key = 'image inspect' if args[1:3] == ['image', 'inspect'] else args[1]
            recorded.append((key, kwargs.get('timeout'), kwargs.get('show_output', False)))
            return self.fake_docker(args, output, **kwargs)
        for options, expected_build in (((), 1800), (('--build-timeout', '300'), 300)):
            with self.subTest(options=options):
                recorded.clear()
                code, out, err = self.execute_main(*options, runner=recorder)
                self.assertEqual(code, 0, err)
                self.assertEqual(recorded, [
                    ('info', 30, False),
                    ('build', expected_build, True),
                    ('image inspect', 30, False),
                    ('run', 120, False),
                ])

    def test_invalid_build_timeouts_are_refused_before_docker(self):
        """AC-ENG-134-04: zero, negative and non-numeric values exit 2 with no Docker call."""
        for value in ('0', '-1', 'abc'):
            with self.subTest(value=value):
                with mock.patch.object(candidate, 'run') as docker_run, \
                        mock.patch.object(candidate.subprocess, 'run') as subprocess_run, \
                        contextlib.redirect_stderr(io.StringIO()), \
                        contextlib.redirect_stdout(io.StringIO()):
                    with self.assertRaises(SystemExit) as caught:
                        self.run_main('--build-timeout', value)
                self.assertEqual(caught.exception.code, 2)
                docker_run.assert_not_called()
                subprocess_run.assert_not_called()

    def test_successful_run_prints_no_output(self):
        """AC-ENG-134-05."""
        output = self.root / 'work' / 'child.log'
        output.parent.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            text = candidate.run([sys.executable, '-c', 'print("Synthetic build step")'],
                                 output, show_output=True)
        self.assertEqual(text, 'Synthetic build step\n')
        self.assertEqual(err.getvalue(), '')

    def test_successful_main_prints_only_the_json_result(self):
        """AC-ENG-134-05."""
        code, out, err = self.execute_main()
        self.assertEqual(code, 0, err)
        self.assertEqual(err, '')
        self.assertEqual(json.loads(out)['status'], 'passed')

    def test_development_guide_records_the_limits_and_output_destination(self):
        """AC-ENG-134-08."""
        guide = (ROOT / 'docs/development.md').read_text(encoding='utf-8')
        paragraphs = [' '.join(paragraph.split()) for paragraph in guide.split('\n\n')]
        recorded = [paragraph for paragraph in paragraphs if 'ENG-134' in paragraph]
        self.assertEqual(len(recorded), 1)
        for phrase in ('--build-timeout 300', '1800 seconds', 'standard error', 'ENG-134',
                       '27 to 53 seconds', '72 seconds', 'never belongs in a pull request'):
            self.assertIn(phrase, recorded[0])
