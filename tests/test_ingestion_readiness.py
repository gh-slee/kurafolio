"""Launcher readiness acceptance, using synthetic profiles and journals.

AC-IMP-108-01, AC-IMP-108-02, AC-IMP-108-03, AC-IMP-108-04, AC-IMP-108-05,
AC-IMP-108-06, AC-IMP-108-07.
"""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
import errno
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import signal
import socket
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import uuid

from kurafolio.ingestion import codec, launcher, readiness
from kurafolio.ingestion.launcher_engine import DockerEngine, EngineError, Run
from kurafolio.ingestion.runtime_profile import (CONTROLS, ReceiptError, read_receipt,
                                                  runtime_profile_digest, validate_receipt)
from tests.test_ingestion_launcher import wrapper

INSTANCE = '70000000-0000-4000-8000-000000000002'
DIGEST = 'c145b9dd96ceb96f8fcdcc9ead48b7a08941e0bdca6267f302f2a263650e6bfb'
EXPECTED_CONTROLS = ('network', 'read_only_root', 'user', 'capabilities', 'no_new_privileges',
                     'ipc', 'pids', 'memory', 'cpu_quota', 'cpu_time', 'nofile', 'core', 'tmpfs',
                     'environment', 'docker_socket', 'output_limits', 'wall_clock', 'descendants')
EXPECTED_PROFILE = {
    'version': 1,
    'profile': ['--user', '10001:10001', '--read-only', '--cap-drop', 'ALL',
                '--security-opt', 'no-new-privileges', '--network', 'none', '--ipc', 'none',
                '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=33554432,uid=10001,gid=10001',
                '--memory', '268435456', '--memory-swap', '268435456', '--cpus', '1',
                '--pids-limit', '16', '--ulimit', 'cpu=2:2', '--ulimit', 'nofile=64:64',
                '--ulimit', 'core=0:0', '-i'],
    'environment': ['PATH=/usr/local/bin:/usr/bin:/bin', 'LANG=C.UTF-8', 'LC_ALL=C.UTF-8',
                    'TZ=UTC', 'HOME=/nonexistent', 'PYTHONDONTWRITEBYTECODE=1',
                    'PYTHONHASHSEED=0', 'PYTHONUNBUFFERED=1'],
    'entry': ['/usr/bin/env', '-i', 'PATH=/usr/local/bin:/usr/bin:/bin', 'LANG=C.UTF-8',
              'LC_ALL=C.UTF-8', 'TZ=UTC', 'HOME=/nonexistent', 'PYTHONDONTWRITEBYTECODE=1',
              'PYTHONHASHSEED=0', 'PYTHONUNBUFFERED=1', 'python', '-I',
              '/app/src/kurafolio/ingestion/runner_child.py'],
    'limits': {'setup_seconds': 30, 'execution_seconds': 10, 'reap_seconds': 5,
               'join_seconds': 2, 'remove_seconds': 5},
}
ENGINE = {'version': '29.6.1', 'os': 'linux', 'architecture': 'arm64'}
REPOSITORY = 'synthetic/readiness'
STAMP = '2026-11-29T12:00:00+00:00'
CANARY = 'kurafolio-canary-7f3a'
DESKTOP_INTERFACES = ('lo', 'tunl0', 'gre0', 'gretap0', 'erspan0', 'ip_vti0', 'ip6_vti0',
                      'sit0', 'ip6tnl0', 'ip6gre0')
FACTS = {
    'uid': 10001, 'gid': 10001, 'euid': 10001, 'egid': 10001, 'groups': [10001],
    'environment': {'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8',
                    'LC_ALL': 'C.UTF-8', 'TZ': 'UTC', 'HOME': '/nonexistent',
                    'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONHASHSEED': '0',
                    'PYTHONUNBUFFERED': '1'},
    'rlimit_cpu': [2, 2], 'rlimit_nofile': [64, 64], 'rlimit_core': [0, 0],
    'cap_eff': 0, 'cap_prm': 0, 'cap_bnd': 0, 'no_new_privs': 1, 'root_options': 'ro,relatime',
    'tmp_mount': {'fstype': 'tmpfs', 'options': 'rw,nosuid,nodev,noexec',
                  'super_options': 'rw,size=32768k,uid=10001,gid=10001'},
    'shm_mounted': False, 'interfaces': list(DESKTOP_INTERFACES),
    'sysfs_interfaces': sorted(DESKTOP_INTERFACES),
    'interface_state': {'lo': {'flags': 73, 'ipv4': 1, 'ipv6': 1}, **{
        name: {'flags': 128, 'ipv4': 0, 'ipv6': 0} for name in DESKTOP_INTERFACES[1:]
    }},
    'ipv4_routes': 0, 'ipv6_non_lo_routes': 0,
    'udp_unreachable': True, 'write_errnos': [errno.EROFS] * 3, 'tmp_writable': True,
    'tmp_exec_denied': True, 'tmp_fill_bytes': 33554432, 'tmp_fill_enospc': True,
    'fd_count': 61, 'fd_emfile': True, 'fork_count': 15, 'fork_eagain': True,
    'shm_create_failed': True, 'memory_max': '268435456', 'swap_max': '0', 'pids_max': '16',
    'cpu_max': '100000 100000', 'burners': 4, 'cpu_ratio_milli': 1000, 'throttled_delta': 10,
    'sockets_present': [False, False, False],
}


def expected_receipt():
    return {
        'version': 1, 'instance_id': INSTANCE, 'credential_epoch': '1',
        'runtime_profile_digest': DIGEST, 'image_digests': ['b' * 64], 'engine': dict(ENGINE),
        'controls': dict.fromkeys(EXPECTED_CONTROLS, 'verified'),
        'checked_at': {'tag': 'instant', 'token': STAMP, 'zone': None, 'fractional_digits': 0},
        'ok': True,
    }


def _run(outcome=None, *, output=None, oom=False, code=0):
    return Run(output, outcome, outcome == 'output_limit', code, oom,
               outcome in ('wall_limit', 'output_limit'), STAMP)


def passing_runs():
    return {
        'inspect': _run(output=codec.encode(FACTS)),
        'memory': _run('resource_exit', oom=True, code=137),
        'cpu_time': _run('resource_exit', code=137),
        'stdout': _run('output_limit', code=137),
        'stderr': _run('output_limit', code=137),
        'sleep': _run('wall_limit', code=137),
        'descendant': _run('wall_limit', code=137),
    }


class FakeEngine:
    def __init__(self):
        self.created = {}
        self.creates = []
        self.killed = []
        self.removed = set()
        self.image_calls = []
        self.server_calls = 0
        self.clock = 0
        self.fail_start = None
        self.fail_create = None
        self.fail_remove = None
        self.fail_image_at = None
        self.wrong_image = False
        self.fail_server = False
        self.inspect_outputs = {}

    def create(self, **_):
        raise AssertionError('readiness must use create_local')

    def create_local(self, *, reference, labels, entry):
        digest = reference.rsplit('@sha256:', 1)[1]
        op = dict(labels)['kurafolio.readiness.operation']
        self.creates.append((digest, op, labels, entry))
        if self.fail_create == op:
            raise EngineError('import_runner_unavailable')
        engine_id = f'{len(self.creates):064x}'
        self.created[engine_id] = (digest, op)
        return engine_id

    def image(self, reference):
        self.image_calls.append(reference)
        if self.fail_image_at and len(self.image_calls) >= self.fail_image_at:
            if self.wrong_image:
                return 'f' * 64
            raise EngineError('import_runner_unavailable')
        return 'sha256:' + reference.rsplit('@sha256:', 1)[1]

    def server(self):
        self.server_calls += 1
        if self.fail_server:
            raise EngineError('import_runner_unavailable')
        return dict(ENGINE)

    def find(self, *_):
        raise AssertionError('readiness must not sweep labels')

    def start(self, engine_id, frame, *, execution_limit):
        digest, op = self.created[engine_id]
        if frame != op.encode() or execution_limit != (2 if op == 'descendant' else 10):
            raise AssertionError('unexpected probe inputs')
        if op == self.fail_start:
            raise EngineError('import_runner_unavailable')
        self.clock += execution_limit
        run = passing_runs()[op]
        if op == 'inspect' and digest in self.inspect_outputs:
            run = replace(run, output=self.inspect_outputs[digest])
        return run

    def kill(self, engine_id):
        self.killed.append(engine_id)

    def remove(self, engine_id):
        if self.created[engine_id][1] == self.fail_remove:
            return False
        self.removed.add(engine_id)
        return True

    def inspect(self, engine_id):
        return None if engine_id in self.removed else {}


class ConfigFixture:
    def _configure(self, digests=('b' * 64,), instance=INSTANCE):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.output = root / 'receipt.json'
        self.config = root / 'launcher.json'
        self.profiles = root / 'profiles.json'
        self.journal = root / 'journal'
        self.journal.mkdir(mode=0o700)
        self.journal.joinpath('sentinel').write_bytes(b'keep')
        self.tls = [root / name for name in ('ca.pem', 'cert.pem', 'key.pem')]
        for item in self.tls:
            item.touch(mode=0o600)
        self.instance = instance
        config = {
            'version': 1, 'instance_id': instance, 'credential_epoch': '1',
            'bind_address': '127.0.0.1', 'bind_port': 24443, 'image_repository': REPOSITORY,
            'journal_directory': str(self.journal), 'profiles_file': str(self.profiles),
            'server_tls': {**dict(zip(('ca_file', 'cert_file', 'key_file'), map(str, self.tls))),
                           'peer_dns': 'synthetic-worker'},
        }
        self.config.write_bytes(codec.encode(config))
        self.config.chmod(0o600)
        profiles = []
        for digest in digests:
            profile = wrapper()
            profile['image_digest'] = digest
            profile.pop('profile_digest')
            profiles.append({**profile, 'profile_digest': codec.digest(profile)})
        self.profiles.write_bytes(codec.encode(profiles))

    def _args(self, command='readiness'):
        return [command, '--config', str(self.config), '--output', str(self.output)]

    def _assert_journal(self):
        self.assertEqual({'sentinel': b'keep'}, {p.name: p.read_bytes() for p in self.journal.iterdir()})


class ReadinessTests(ConfigFixture, unittest.TestCase):
    def invoke(self, engine, *, monotonic=None):
        output, errors = io.StringIO(), io.StringIO()
        original = readiness.main

        def run(options):
            return original(options, engine=engine, now=lambda: datetime.fromisoformat(STAMP))

        with (redirect_stdout(output), redirect_stderr(errors),
              patch.object(readiness, 'main', side_effect=run),
              patch.object(readiness.time, 'monotonic',
                           side_effect=monotonic or (lambda: engine.clock))):
            code = launcher.main(self._args())
        return code, output.getvalue(), errors.getvalue()

    def test_ac_imp_108_01_profile_contract(self):
        literal = json.dumps(EXPECTED_PROFILE, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        self.assertEqual(DIGEST, hashlib.sha256(literal.encode()).hexdigest())
        self.assertEqual(DIGEST, runtime_profile_digest())
        self.assertEqual(EXPECTED_CONTROLS, CONTROLS)

    def test_ac_imp_108_01_canonical_passing_receipt(self):
        self._configure()
        engine = FakeEngine()
        old_mask = os.umask(0)
        try:
            self.assertEqual((0, '{"failed":[],"ok":true}\n', ''), self.invoke(engine))
        finally:
            os.umask(old_mask)
        self.assertEqual(codec.encode(expected_receipt()), self.output.read_bytes())
        self.assertEqual(0o600, self.output.stat().st_mode & 0o777)
        self.assertEqual(expected_receipt(), read_receipt(self.output))
        self.assertEqual(7, len(engine.created))
        for _, op, labels, entry in engine.creates:
            self.assertEqual(('/usr/bin/env', '-i'), entry[:2])
            self.assertEqual('/app/src/kurafolio/ingestion/readiness_probe.py', entry[-1])
            self.assertEqual(INSTANCE, dict(labels)['kurafolio.readiness.instance'])
            self.assertEqual(op, dict(labels)['kurafolio.readiness.operation'])
            self.assertRegex(dict(labels)['kurafolio.readiness.run'], '^[a-f0-9]{64}$')

    def test_ac_imp_108_01_images_sorted_deduplicated(self):
        self._configure(('c' * 64, 'b' * 64, 'c' * 64))
        engine = FakeEngine()
        self.assertEqual(0, self.invoke(engine)[0])
        self.assertEqual(['b' * 64, 'c' * 64], read_receipt(self.output)['image_digests'])
        self.assertEqual([(digest * 64, op) for digest in ('b', 'c') for op in readiness.OPERATIONS],
                         [record[:2] for record in engine.creates])

    def test_ac_imp_108_02_each_control_fails_independently(self):
        fact_cases = [
            ('network', {'interfaces': ['lo', 'eth0']}),
            ('read_only_root', {'root_options': 'rw'}),
            ('user', {'uid': 0}), ('capabilities', {'cap_bnd': 1}),
            ('no_new_privileges', {'no_new_privs': 0}), ('ipc', {'shm_mounted': True}),
            ('pids', {'fork_eagain': False}), ('memory', {'memory_max': 'max'}),
            ('cpu_quota', {'cpu_ratio_milli': 2000}), ('cpu_quota', {'burners': 1}),
            ('cpu_time', {'rlimit_cpu': [4, 4]}), ('nofile', {'fd_emfile': False}),
            ('core', {'rlimit_core': [1024, 1024]}), ('tmpfs', {'tmp_exec_denied': False}),
            ('environment', {'environment': {**FACTS['environment'], 'EXTRA': '1'}}),
            ('docker_socket', {'sockets_present': [False, True, False]}),
            ('pids', {'fork_count': 16, 'fork_eagain': False}),
            ('pids', {'fork_count': 3, 'fork_eagain': False}),
            ('nofile', {'fd_count': 64, 'fd_emfile': False}),
        ]
        good = {op: readiness.Observed(run, 10, True) for op, run in passing_runs().items()}
        for name, update in fact_cases:
            with self.subTest(name=name, update=update):
                result = readiness.classify({**FACTS, **update}, good)
                self.assertEqual({name}, {key for key, passed in result.items() if not passed})

        run_cases = [
            ('memory', 'memory', readiness.Observed(_run('child_error', code=3), 1, True)),
            ('output_limits', 'stdout', readiness.Observed(_run(), 1, True)),
            ('output_limits', 'stderr', readiness.Observed(_run(), 1, True)),
            ('wall_clock', 'sleep', readiness.Observed(_run(), 10, True)),
            ('wall_clock', 'sleep', readiness.Observed(_run('wall_limit'), 15, True)),
            ('descendants', 'descendant', replace(good['descendant'], removed=False)),
        ]
        for name, op, observation in run_cases:
            with self.subTest(name=name, op=op, observation=observation):
                result = readiness.classify(FACTS, {**good, op: observation})
                self.assertEqual({name}, {key for key, passed in result.items() if not passed})

    def test_ac_imp_108_02_network_interface_rule(self):
        runs = {op: readiness.Observed(run, 10, True) for op, run in passing_runs().items()}
        self.assertEqual(DESKTOP_INTERFACES[1:], readiness.FALLBACK_TUNNELS)
        self.assertTrue(all(readiness.classify(FACTS, runs).values()))
        only_lo = {**FACTS, 'interfaces': ['lo'], 'sysfs_interfaces': ['lo'],
                   'interface_state': {'lo': FACTS['interface_state']['lo']}}
        self.assertTrue(all(readiness.classify(only_lo, runs).values()))

        def with_state(name, **change):
            altered = deepcopy(FACTS)
            altered['interface_state'][name].update(change)
            return altered

        unknown = deepcopy(FACTS)
        unknown['interfaces'].append('eth0')
        unknown['sysfs_interfaces'] = sorted(unknown['interfaces'])
        unknown['interface_state']['eth0'] = {'flags': 4099, 'ipv4': 1, 'ipv6': 1}
        missing_lo = deepcopy(FACTS)
        missing_lo['interfaces'].remove('lo')
        missing_lo['sysfs_interfaces'].remove('lo')
        del missing_lo['interface_state']['lo']
        no_ipv6 = deepcopy(FACTS)
        for value in no_ipv6['interface_state'].values():
            value['ipv6'] = None
        no_erspan = deepcopy(FACTS)
        del no_erspan['interface_state']['erspan0']
        bad_cases = {
            'unknown interface': unknown,
            'up': with_state('gre0', flags=129),
            'IPv4': with_state('tunl0', ipv4=1),
            'IPv6': with_state('sit0', ipv6=1),
            'unreadable flags': with_state('ip6tnl0', flags=None),
            'unreadable IPv4': with_state('ip_vti0', ipv4=None),
            'unreadable IPv6': no_ipv6,
            'boolean flags': with_state('gre0', flags=True),
            'boolean IPv4': with_state('gre0', ipv4=False),
            'negative flags': with_state('gre0', flags=-1),
            'invalid flag width': with_state('gre0', flags=0x100000000),
            'negative IPv6': with_state('gre0', ipv6=-1),
            'missing lo': missing_lo,
            'duplicate interface': {**FACTS, 'interfaces': [*DESKTOP_INTERFACES, 'gre0']},
            'missing sysfs device': {**FACTS, 'sysfs_interfaces': sorted(
                name for name in DESKTOP_INTERFACES if name != 'sit0')},
            'unreadable sysfs': {**FACTS, 'sysfs_interfaces': None},
            'missing state key': no_erspan,
            'extra state key': {**FACTS, 'interface_state': {
                **FACTS['interface_state'], 'eth0': {'flags': 0, 'ipv4': 0, 'ipv6': 0}}},
            'extra evidence': with_state('gre0', mac='synthetic'),
            'unreadable interface state': {**FACTS, 'interface_state': None},
        }
        for label, facts in bad_cases.items():
            with self.subTest(label=label):
                self.assertEqual({'network'}, {name for name, passed in
                                              readiness.classify(facts, runs).items() if not passed})

    def test_ac_imp_108_02_bounded_interface_state_parsers(self):
        source = Path(readiness.__file__).with_name('readiness_probe.py')
        spec = importlib.util.spec_from_file_location('readiness_probe', source)
        probe = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(probe)
        indexes = {1: 'lo', 2: 'gre0'}

        def header(length, kind, sequence=1, flags=0):
            return struct.pack('=IHHII', length, kind, flags, sequence, 0)

        def message(family=socket.AF_INET, index=2, sequence=1):
            return header(24, 20, sequence) + struct.pack('=BBBBI', family, 0, 0, 0, index)

        done = header(16, 3)
        self.assertEqual({'lo': 0, 'gre0': 1}, probe._parse_addr_dump([message() + done], indexes))
        self.assertEqual({'lo': 0, 'gre0': 1}, probe._parse_addr_dump(iter([message(), done]), indexes))
        self.assertEqual({'lo': 0, 'gre0': 2},
                         probe._parse_addr_dump([message() + message() + done], indexes))
        for bad in ([header(16, 2)], [header(16, 99)], [header(8, 20)], [header(128, 20)],
                    [message(sequence=2), done], [message(family=socket.AF_INET6), done],
                    [message(index=9), done], [message()], [header(16, 3, flags=0x10)],
                    [header(20, 3) + struct.pack('=i', -errno.EINTR)]):
            with self.subTest(buffers=bad):
                self.assertIsNone(probe._parse_addr_dump(bad, indexes))

        valid = b'00000000000000000000000000000001 01 80 10 80 lo\n'
        names = ['lo', 'sit0']
        self.assertEqual({'lo': 1, 'sit0': 0}, probe._parse_if_inet6(valid, names))
        self.assertEqual({'lo': 0, 'sit0': 0}, probe._parse_if_inet6(b'', names))
        for invalid in (valid.replace(b' 80 lo', b' lo'), valid[1:],
                        valid.replace(b' lo', b' eth0'), b'\xff', b'x' * 65537, None):
            with self.subTest(invalid=None if invalid is None else invalid[:80]):
                self.assertIsNone(probe._parse_if_inet6(invalid, names))

        with TemporaryDirectory() as raw:
            root = Path(raw)
            (root / 'lo').mkdir()
            (root / 'gre0').symlink_to(root / 'lo', target_is_directory=True)
            (root / 'bonding_masters').write_bytes(b'')
            self.assertEqual(['gre0', 'lo'], probe._sysfs_interfaces(root))
            self.assertIsNone(probe._sysfs_interfaces(root / 'missing'))

    def test_ac_imp_108_02_failure_on_one_image_marks_receipt_failed(self):
        self._configure(('b' * 64, 'c' * 64))
        engine = FakeEngine()
        engine.inspect_outputs['c' * 64] = codec.encode({**FACTS, 'interfaces': ['lo', 'eth0']})
        self.assertEqual((1, '{"failed":["network"],"ok":false}\n', ''), self.invoke(engine))
        receipt = read_receipt(self.output)
        self.assertFalse(receipt['ok'])
        self.assertEqual({'network'}, {name for name, flag in receipt['controls'].items()
                                       if flag == 'failed'})

    def test_ac_imp_108_02_invalid_or_oversized_facts(self):
        for output in (codec.encode(FACTS) + b'\n', b'{"uid":1.1}', b'x' * 16385):
            with self.subTest(size=len(output)):
                self._configure()
                engine = FakeEngine()
                engine.inspect_outputs['b' * 64] = output
                self.assertEqual(1, self.invoke(engine)[0])
                self.assertEqual({'output_limits', 'wall_clock', 'descendants'}, {
                    name for name, state in read_receipt(self.output)['controls'].items()
                    if state == 'verified'
                })

    @unittest.skipUnless(hasattr(os, 'fork'), 'fork is unavailable')
    def test_ac_imp_108_02_probe_resource_ceilings_under_host_limits(self):
        script = Path(readiness.__file__).with_name('readiness_probe.py')
        setup = '''
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location('readiness_probe', sys.argv[1])
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)
'''
        for function, limit in (('_fork_test', 16), ('_fd_test', 64), ('_memory', None)):
            with self.subTest(function=function):
                body = f'count, _ = probe.{function}()\nprint(count)\n'
                if function == '_fork_test':
                    body += """try:
    os.waitpid(-1, os.WNOHANG)
except ChildProcessError:
    pass
else:
    raise AssertionError('a child remained')
"""
                elif function == '_memory':
                    body = 'probe._memory()'
                completed = subprocess.run([sys.executable, '-I', '-c', setup + body, str(script)],
                                           capture_output=True, timeout=3 if function == '_fork_test' else 10)
                if limit is None:
                    self.assertEqual((3, b'', b''), (completed.returncode, completed.stdout,
                                                     completed.stderr))
                else:
                    self.assertEqual(0, completed.returncode, completed.stderr)
                    self.assertLessEqual(int(completed.stdout), limit)

    def test_ac_imp_108_03_missing_or_wrong_image_and_unavailable_engine(self):
        for missing, wrong, server, code in (
            (True, False, False, 'image_unavailable'),
            (True, True, False, 'image_unavailable'),
            (False, False, True, 'engine_unavailable'),
        ):
            with self.subTest(wrong=wrong, server=server):
                self._configure()
                engine = FakeEngine()
                engine.fail_image_at = 1 if missing else None
                engine.wrong_image, engine.fail_server = wrong, server
                with self.assertLogs('kurafolio.launcher.readiness', 'ERROR') as logs:
                    self.assertEqual((2, '', ''), self.invoke(engine))
                self.assertEqual([f'readiness_refused code={code}'], [r.msg % r.args for r in logs.records])
                self.assertEqual(int(server), engine.server_calls)
                self.assertFalse(self.output.exists())
                self.assertEqual([], engine.creates)

    def test_ac_imp_108_03_references_match_launcher(self):
        self._configure(('b' * 64, 'c' * 64))
        config = launcher.load_config(self.config)
        engine = FakeEngine()
        pristine = self.journal.parent / 'pristine-journal'
        pristine.mkdir(mode=0o700)
        incumbent = launcher.Launcher(replace(config, journal_directory=pristine), engine)
        self.assertEqual(incumbent._reference,
                         readiness.resolve_images(config, incumbent.profiles, engine))

    def test_ac_imp_108_03_create_argv_parity_and_server_validation(self):
        engine = DockerEngine()
        args = dict(reference=REPOSITORY + '@sha256:' + 'b' * 64, labels=(('probe', '1'),),
                    entry=('/usr/bin/env', '-i'))
        with patch.object(engine, '_run', return_value=subprocess.CompletedProcess([], 0, b'a' * 64)) as run:
            self.assertEqual('a' * 64, engine.create(**args))
            self.assertEqual('a' * 64, engine.create_local(**args))
        original = run.call_args_list[0].args[0]
        local = run.call_args_list[1].args[0]
        self.assertEqual(original[:1] + ['--pull', 'never'] + original[1:], local)
        self.assertEqual(EXPECTED_PROFILE['profile'], original[1:1 + len(EXPECTED_PROFILE['profile'])])

        good = {'Version': '29.6.1', 'Os': 'linux', 'Arch': 'arm64'}
        with patch.object(engine, '_run', return_value=subprocess.CompletedProcess([], 0, codec.encode(good))) as run:
            self.assertEqual(ENGINE, engine.server())
            run.assert_called_once_with(['version', '--format', '{{json .Server}}'])
        for bad in (b'null', b'{', b'{}', codec.encode({**good, 'Version': 'private-path'}),
                    codec.encode({**good, 'Arch': 's390x'}), codec.encode({**good, 'Os': 'windows'})):
            with self.subTest(bad=bad), patch.object(
                    engine, '_run', return_value=subprocess.CompletedProcess([], 0, bad)):
                with self.assertRaisesRegex(EngineError, '^import_runner_unavailable$'):
                    engine.server()

    def test_ac_imp_108_03_image_loss_before_during_and_after_probing(self):
        for kind, fail_at, fail_create, fail_remove, bad_digest, count, code in (
            ('disappeared', 3, 'cpu_time', None, False, 3, 2),
            ('mismatch', 3, 'cpu_time', None, True, 3, 2),
            ('final recheck', 3, None, None, False, 14, 2),
            ('precedence', 3, 'cpu_time', 'memory', False, 2, 3),
        ):
            with self.subTest(kind=kind):
                self._configure(('b' * 64, 'c' * 64))
                engine = FakeEngine()
                engine.fail_image_at, engine.fail_create = fail_at, fail_create
                engine.fail_remove, engine.wrong_image = fail_remove, bad_digest
                with self.assertLogs('kurafolio.launcher.readiness', 'ERROR') as logs:
                    self.assertEqual((code, '', ''), self.invoke(engine))
                expected = 'probe_cleanup_pending' if code == 3 else 'image_unavailable'
                self.assertEqual([f'readiness_refused code={expected}'],
                                 [r.msg % r.args for r in logs.records])
                self.assertEqual(count, len(engine.creates))
                self.assertFalse(self.output.exists())
                self.assertEqual(set(engine.created), set(engine.killed))
                self.assertEqual(len(engine.created) - (code == 3), len(engine.removed))

    def test_ac_imp_108_03_create_failure_with_image_present(self):
        self._configure()
        engine = FakeEngine()
        engine.fail_create = 'cpu_time'
        self.assertEqual((1, '{"failed":["cpu_time"],"ok":false}\n', ''), self.invoke(engine))
        self.assertEqual(7, len(engine.creates))
        self.assertEqual(3, len(engine.image_calls))
        self.assertEqual('failed', read_receipt(self.output)['controls']['cpu_time'])

    def test_ac_imp_108_04_receipt_shape_and_canonical_file(self):
        self._configure()
        good = expected_receipt()
        other_instant = {**good, 'checked_at': {'tag': 'instant', 'token': '2026-11-29T07:00:00.123456-05:00',
                                               'zone': None, 'fractional_digits': 6}}
        for value in (good, other_instant):
            self.output.write_bytes(codec.encode(value))
            self.assertEqual(value, validate_receipt(value))
            self.assertEqual(value, read_receipt(self.output))
        cases = {
            'extra key': {**good, 'extra': False}, 'missing key': {k: v for k, v in good.items() if k != 'ok'},
            'boolean version': {**good, 'version': True},
            'inconsistent ok': {**good, 'controls': {**good['controls'], 'network': 'failed'}},
            'missing control': {**good, 'controls': {k: v for k, v in good['controls'].items() if k != 'network'}},
            'unsorted': {**good, 'image_digests': ['c' * 64, 'b' * 64]},
            'duplicate': {**good, 'image_digests': ['b' * 64] * 2},
            'prefix': {**good, 'image_digests': ['sha256:' + 'b' * 64]},
            'date only': {**good, 'checked_at': {**good['checked_at'], 'tag': 'date_only'}},
            'invalid time': {**good, 'checked_at': {**good['checked_at'], 'token': 'yesterday'}},
            'engine os': {**good, 'engine': {**ENGINE, 'os': 'windows'}},
        }
        for case, value in cases.items():
            with self.subTest(case=case):
                with self.assertRaisesRegex(ReceiptError, '^invalid_receipt$'):
                    validate_receipt(value)
                self.output.write_bytes(codec.encode(value))
                with self.assertRaisesRegex(ReceiptError, '^invalid_receipt$'):
                    read_receipt(self.output)

        data = codec.encode(good)
        for blob in (data + b'\n', json.dumps(good, indent=2).encode(),
                     data.replace(b'"version":1', b'"version":1,"version":1'),
                     data.replace(b'"version":1', b'"version":1.0'), b'x' * 65537):
            self.output.write_bytes(blob)
            with self.assertRaisesRegex(ReceiptError, '^invalid_receipt$'):
                read_receipt(self.output)
        self.output.write_bytes(data)
        symlink, hardlink = self.output.with_suffix('.sym'), self.output.with_suffix('.hard')
        symlink.symlink_to(self.output)
        os.link(self.output, hardlink)
        for path in (symlink, hardlink, self.output, self.output.parent):
            with self.assertRaisesRegex(ReceiptError, '^invalid_receipt$'):
                read_receipt(path)

    def test_ac_imp_108_04_receipt_fifo_swap_does_not_block(self):
        self._configure()
        self.output.write_bytes(codec.encode(expected_receipt()))
        fifo = self.output.with_suffix('.fifo')
        os.mkfifo(fifo)
        original_open = os.open

        def swap(path, flags):
            # Fail before opening the FIFO if the reader regresses to a blocking open.
            self.assertTrue(flags & os.O_NONBLOCK)
            fifo.replace(path)
            return original_open(path, flags)

        with patch.object(os, 'open', side_effect=swap) as opened:
            with self.assertRaisesRegex(ReceiptError, '^invalid_receipt$'):
                read_receipt(self.output)
        opened.assert_called_once()
        self.assertTrue(self.output.is_fifo())

    def test_ac_imp_108_04_existing_output_never_replaced(self):
        self._configure()
        self.output.write_bytes(b'keep')
        engine = FakeEngine()
        with self.assertLogs('kurafolio.launcher.readiness', 'ERROR'):
            self.assertEqual(2, self.invoke(engine)[0])
        self.assertEqual(b'keep', self.output.read_bytes())
        self.output.unlink()
        self.output.symlink_to('missing')
        with self.assertLogs('kurafolio.launcher.readiness', 'ERROR') as logs:
            self.assertEqual(2, self.invoke(engine)[0])
        self.assertEqual(Path('missing'), self.output.readlink())
        self.assertEqual('readiness_refused code=output_exists', logs.records[0].getMessage())
        self.assertEqual([], engine.image_calls)

    def test_ac_imp_108_04_writer_race_and_write_failure(self):
        self._configure()
        with patch.object(readiness.os, 'fsync', side_effect=OSError('synthetic failure')):
            with self.assertRaisesRegex(readiness.Refused, '^invalid_config$'):
                readiness.write_receipt(self.output, expected_receipt())
        self.assertFalse(self.output.exists())
        self.output.write_bytes(b'keep')
        with self.assertRaisesRegex(readiness.Refused, '^output_exists$'):
            readiness.write_receipt(self.output, expected_receipt())
        self.assertEqual(b'keep', self.output.read_bytes())

    def test_ac_imp_108_05_cleanup_is_exact_and_journal_untouched(self):
        self._configure()
        engine = FakeEngine()
        engine.fail_start = 'stdout'
        with (patch.object(launcher, 'Launcher', side_effect=AssertionError('journal')),
              patch.object(launcher, 'LauncherJournal', side_effect=AssertionError('journal'))):
            self.assertEqual(1, self.invoke(engine)[0])
        self.assertEqual('failed', read_receipt(self.output)['controls']['output_limits'])
        self.assertEqual(set(engine.created), set(engine.killed))
        self.assertEqual(set(engine.created), engine.removed)
        self._assert_journal()
        for command in ('serve', 'check'):
            with self.subTest(command=command), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as status:
                    launcher.main(self._args(command))
                self.assertEqual(2, status.exception.code)

    def test_ac_imp_108_05_interrupted_probe_checks_removal(self):
        for fail_remove, code in ((None, 130), ('inspect', 3)):
            with self.subTest(fail_remove=fail_remove):
                self._configure()
                engine = FakeEngine()
                engine.fail_remove = fail_remove
                with patch.object(engine, 'start', side_effect=KeyboardInterrupt):
                    self.assertEqual(code, self.invoke(engine)[0])
                self.assertEqual(set(engine.created), set(engine.killed))
                self.assertEqual(set(engine.created) if fail_remove is None else set(), engine.removed)
                self.assertFalse(self.output.exists())
                self._assert_journal()

    def test_ac_imp_108_05_signals_defer_through_exact_cleanup(self):
        signums = (signal.SIGTERM, signal.SIGINT)
        handlers = tuple(signal.getsignal(signum) for signum in signums)
        methods = ('create_local', 'start', 'kill', 'remove', 'inspect')
        for signum in signums:
            for stage in (*methods, 'after_create'):
                for fail_cleanup in (False, True):
                    with self.subTest(signum=signum, stage=stage, fail_cleanup=fail_cleanup):
                        self._configure()
                        engine = FakeEngine()
                        engine.fail_remove = 'inspect' if fail_cleanup else None
                        called, delivered = [], []

                        def interrupt(at):
                            if at == stage and not delivered:
                                delivered.append(at)
                                signal.raise_signal(signum)

                        def wrap(name, method):
                            def call(*args, **kwargs):
                                called.append((name, args[0] if args else None))
                                interrupt(name)
                                return method(*args, **kwargs)
                            return call

                        def clock():
                            interrupt('after_create')
                            return engine.clock

                        with ExitStack() as stack:
                            for name in methods:
                                stack.enter_context(patch.object(engine, name, wrap(name, getattr(engine, name))))
                            if fail_cleanup:
                                logs = stack.enter_context(self.assertLogs('kurafolio.launcher.readiness', 'ERROR'))
                            else:
                                stack.enter_context(self.assertNoLogs('kurafolio.launcher.readiness'))
                            result = self.invoke(engine, monotonic=clock)
                        self.assertEqual([stage], delivered)
                        self.assertEqual((3 if fail_cleanup else 130, '', ''), result)
                        if fail_cleanup:
                            self.assertEqual(['readiness_refused code=probe_cleanup_pending'],
                                             [record.getMessage() for record in logs.records])
                        engine_id, = engine.created
                        prefix = [('create_local', None)]
                        if stage not in ('create_local', 'after_create'):
                            prefix.append(('start', engine_id))
                        self.assertEqual(prefix + [(name, engine_id) for name in ('kill', 'remove', 'inspect')],
                                         called)
                        self.assertEqual(set() if fail_cleanup else {engine_id}, engine.removed)
                        self.assertEqual(handlers, tuple(signal.getsignal(sig) for sig in signums))
                        self.assertFalse(self.output.exists())
                        self._assert_journal()

    def test_ac_imp_108_05_06_start_exceptions_are_contained(self):
        failures = (
            lambda engine_id: subprocess.TimeoutExpired(['docker', 'start', engine_id, CANARY], 1),
            lambda _: UnicodeDecodeError('ascii', b'\xff', 0, 1, CANARY),
        )
        for failure in failures:
            with self.subTest(failure=failure):
                self._configure()
                engine = FakeEngine()
                start = engine.start

                def fail(engine_id, frame, *, execution_limit):
                    if frame == b'stdout':
                        raise failure(engine_id)
                    return start(engine_id, frame, execution_limit=execution_limit)

                with patch.object(engine, 'start', fail), self.assertNoLogs('kurafolio', 'DEBUG'):
                    code, output, errors = self.invoke(engine)
                self.assertEqual((1, '{"failed":["output_limits"],"ok":false}\n', ''), (code, output, errors))
                self.assertEqual(set(engine.created), set(engine.killed))
                self.assertEqual(set(engine.created), engine.removed)
                self.assertEqual(len(readiness.OPERATIONS), len(engine.created))
                self.assertEqual('failed', read_receipt(self.output)['controls']['output_limits'])
                for token in (CANARY, *engine.created):
                    self.assertNotIn(token, output + errors + self.output.read_text())
                self._assert_journal()

    def test_ac_imp_108_06_content_free_stdout_log_and_receipt(self):
        for failed in (False, True):
            with self.subTest(failed=failed):
                self._configure()
                engine = FakeEngine()
                if failed:
                    engine.inspect_outputs['b' * 64] = codec.encode(
                        {**FACTS, 'groups': [CANARY], 'environment': {'EXTRA': CANARY}})
                with self.assertNoLogs('kurafolio', 'DEBUG'), redirect_stderr(io.StringIO()) as errors:
                    code, out, err = self.invoke(engine)
                self.assertEqual(int(failed), code)
                observed = out + err + errors.getvalue() + self.output.read_text()
                forbidden = (*map(str, (self.config, self.profiles, self.output, *self.tls)),
                             REPOSITORY, *engine.created, CANARY, 'PATH=/usr/local/bin',
                             '"cap_bnd"', '"uid"', '"write_errnos"', '"tmp_mount"')
                for token in forbidden:
                    self.assertNotIn(token, observed)

    def test_ac_imp_108_07_documented_controls(self):
        docs = Path(__file__).resolve().parents[1] / 'docs/web-v2-import-worker.md'
        text = docs.read_text()
        self.assertIn('launcher readiness', text)
        self.assertIn('`test_ac_imp_108_01_04_05_production_probe_receipt`', text)
        self.assertIn('`test_ac_imp_108_02_05_detect_each_weakened_control`', text)
        self.assertIn('| Control | How readiness verifies it | Docker Desktop, Apple Silicon | Native Linux CI |', text)
        for control in CONTROLS:
            self.assertIn(f'| `{control}` |', text)


def _docker(*args):
    return subprocess.run(['docker', *args], capture_output=True, timeout=60, check=True).stdout


def _weaken(args, control):
    edits = {
        'network': ('--network', 1, 'bridge'),
        'read_only_root': ('--read-only', 0, None),
        'user': ('--user', 1, '0:0'),
        'capabilities': ('--cap-drop', 1, None),
        'no_new_privileges': ('--security-opt', 1, None),
        'ipc': ('--ipc', 1, 'private'),
        'pids': ('--pids-limit', 1, None),
        'cpu_quota': ('--cpus', 1, None),
    }
    modified = list(args)
    if control in edits:
        flag, arity, content = edits[control]
        at = modified.index(flag)
        if content is None:
            del modified[at:at + 1 + arity]
        else:
            modified[at + 1] = content
    elif control == 'memory':
        for flag in ('--memory', '--memory-swap'):
            modified[modified.index(flag) + 1] = '536870912'
    elif control in ('cpu_time', 'nofile', 'core'):
        old, new = {
            'cpu_time': ('cpu=2:2', 'cpu=4:4'),
            'nofile': ('nofile=64:64', 'nofile=128:128'),
            'core': ('core=0:0', 'core=1024:1024'),
        }[control]
        modified[modified.index(old)] = new
    elif control == 'tmpfs':
        at = modified.index('--tmpfs') + 1
        modified[at] = modified[at].replace('noexec,', 'exec,')
    elif control == 'environment':
        at = modified.index('/usr/bin/env')
        assert modified[at + 2] == '-i'
        modified.insert(at + 3, 'EXTRA=1')
    elif control == 'docker_socket':
        modified[3:3] = ['--tmpfs', '/run/docker.sock:size=4096']
    else:
        raise AssertionError('unknown control')
    return modified


class _CandidateEngine(DockerEngine):
    def __init__(self, candidate, weaken=None):
        super().__init__()
        self.candidate = candidate
        self.weaken = weaken

    def image(self, reference):
        return self.candidate

    def create_local(self, *, reference, labels, entry):
        return super().create_local(reference=self.candidate, labels=labels, entry=entry)

    def _run(self, args, **kwargs):
        if args[0] == 'create' and self.weaken:
            args = _weaken(args, self.weaken)
        return super()._run(args, **kwargs)


@unittest.skipUnless(os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1'
                     and os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE'),
                     'Explicit Docker readiness and a source-only candidate are required')
class DockerReadinessTests(ConfigFixture, unittest.TestCase):
    def setUp(self):
        self.candidate = os.environ['KURAFOLIO_LAUNCHER_CHILD_IMAGE']
        self.assertRegex(self.candidate, '^sha256:[a-f0-9]{64}$')
        self.candidate_digest = self.candidate.removeprefix('sha256:')

    def _invoke(self, engine=None):
        summary = io.StringIO()
        with redirect_stdout(summary):
            if engine is None:
                code = launcher.main(self._args())
            else:
                with patch.object(readiness, 'DockerEngine', return_value=engine):
                    code = launcher.main(self._args())
        return code, summary.getvalue()

    def _assert_no_containers(self):
        self.assertEqual(b'', _docker('ps', '--all', '--quiet', '--filter',
                                      f'label=kurafolio.readiness.instance={self.instance}'))

    def test_ac_imp_108_01_04_05_production_probe_receipt(self):
        self._configure((self.candidate_digest,), instance=str(uuid.uuid4()))
        engine = _CandidateEngine(self.candidate)
        result = self._invoke(engine)
        self._assert_no_containers()
        self._assert_journal()
        self.assertEqual((0, '{"failed":[],"ok":true}\n'), result)
        receipt = read_receipt(self.output)
        self.assertTrue(receipt['ok'])
        self.assertEqual(dict.fromkeys(EXPECTED_CONTROLS, 'verified'), receipt['controls'])
        self.assertEqual([self.candidate_digest], receipt['image_digests'])
        self.assertEqual(DIGEST, receipt['runtime_profile_digest'])
        architecture = _docker('version', '--format', '{{.Server.Arch}}').decode().strip()
        self.assertEqual(('linux', architecture), (receipt['engine']['os'], receipt['engine']['architecture']))
        original = self.output.read_bytes()
        self.assertEqual(codec.encode(json.loads(original)), original)
        self.assertEqual(0o600, self.output.stat().st_mode & 0o777)
        with self.assertLogs('kurafolio.launcher.readiness', 'ERROR'):
            self.assertEqual((2, ''), self._invoke(engine))
        self.assertEqual(original, self.output.read_bytes())

    def test_ac_imp_108_02_05_detect_each_weakened_control(self):
        controls = ('network', 'read_only_root', 'user', 'capabilities', 'no_new_privileges',
                    'ipc', 'pids', 'memory', 'cpu_quota', 'cpu_time', 'nofile', 'core', 'tmpfs',
                    'environment', 'docker_socket')
        for control in controls:
            with self.subTest(control=control):
                self._configure((self.candidate_digest,), instance=str(uuid.uuid4()))
                result, summary = self._invoke(_CandidateEngine(self.candidate, weaken=control))
                self._assert_no_containers()
                self._assert_journal()
                self.assertEqual(1, result, summary)
                receipt = read_receipt(self.output)
                self.assertFalse(receipt['ok'])
                self.assertEqual('failed', receipt['controls'][control])
                if control in ('network', 'ipc', 'pids'):
                    self.assertEqual([control], json.loads(summary)['failed'])

    def test_ac_imp_108_03_missing_image_never_pulled(self):
        self._configure(('d' * 64,), instance=str(uuid.uuid4()))
        before = sorted(_docker('image', 'ls', '--quiet', '--no-trunc').splitlines())
        with self.assertLogs('kurafolio.launcher.readiness', 'ERROR'):
            self.assertEqual((2, ''), self._invoke())
        self.assertFalse(self.output.exists())
        self._assert_no_containers()
        self.assertEqual(before, sorted(_docker('image', 'ls', '--quiet', '--no-trunc').splitlines()))

    def test_ac_imp_108_03_create_local_refuses_absent_registry_image(self):
        reference = 'docker.io/library/docker@sha256:862099ada15c669000bef53aa4cb9d821262829f45b0dda2159ccb276443043b'
        if subprocess.run(['docker', 'image', 'inspect', reference], capture_output=True,
                          timeout=30, check=False).returncode == 0:
            self.skipTest('The pinned registry image is already present locally')
        self._configure(instance=str(uuid.uuid4()))
        args = ('image', 'ls', '--quiet', '--no-trunc', '--all')
        before = sorted(_docker(*args).splitlines())
        labels = (('kurafolio.readiness.instance', self.instance),)
        with self.assertRaisesRegex(EngineError, '^import_runner_unavailable$'):
            DockerEngine().create_local(reference=reference, labels=labels, entry=readiness.PROBE_ENTRY)
        self._assert_no_containers()
        self.assertEqual(before, sorted(_docker(*args).splitlines()))
