"""Independent IMP-007G contained-launcher acceptance: A07-26 log part and A07-29 to A07-31."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import uuid

from kurafolio.data_sources.compatibility_v1 import builtin_descriptors
from kurafolio.data_sources.contract_v1 import installation_id, primitive
from kurafolio.ingestion import activation_inputs
from kurafolio.ingestion.codec import decode, digest, encode, sha256, validate
from kurafolio.ingestion.contracts import IngestionError
from kurafolio.ingestion.discovery import admit_parser2
from kurafolio.ingestion.launcher import Launcher, LauncherConfig
from kurafolio.ingestion.launcher_engine import ENVIRONMENT, ENTRY, PROFILE, DockerEngine, EngineError
from kurafolio.ingestion.runner_client import (
    ChildOutputCollector, PeerTLS, pack_input, pack_result, unpack_input, unpack_result,
)
from kurafolio.ingestion.worker_config import read_profiles_file
from test_imp007g_support import ROOT
from test_ingestion_worker import INSTANCE, make_peers

OPT_IN = (os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1'
          and bool(os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE')))

PROBE = r'''
import json, os, resource, socket, sys, time
data = sys.stdin.buffer.read(4096).decode("utf-8", "strict")
operation, _, rest = data.partition("\n")
paths = json.loads(rest or "{}").get("paths", [])

if operation == "inspect":
    status = dict(line.split(":", 1) for line in open("/proc/self/status").read().splitlines() if ":" in line)
    print(json.dumps({"uid": os.getuid(), "gid": os.getgid(), "environment": dict(os.environ),
        "cpu": list(resource.getrlimit(resource.RLIMIT_CPU)),
        "nofile": list(resource.getrlimit(resource.RLIMIT_NOFILE)),
        "core": list(resource.getrlimit(resource.RLIMIT_CORE)),
        "cap_effective": int(status.get("CapEff", "1").strip(), 16),
        "no_new_privs": int(status.get("NoNewPrivs", "0").strip()),
        "sockets": [os.path.exists(p) for p in ("/var/run/docker.sock", "/run/postgresql/.s.PGSQL.5432")]}))
elif operation == "network":
    denied = []
    for target in (("1.1.1.1", 53), ("172.17.0.1", 80), ("127.0.0.1", 5432)):
        sock = socket.socket(); sock.settimeout(0.25)
        try:
            sock.connect(target); denied.append(False)
        except OSError:
            denied.append(True)
        finally:
            sock.close()
    print(json.dumps({"denied": denied, "interfaces": [list(v) for v in socket.if_nameindex()],
                      "routes": open("/proc/net/route").read().splitlines()[1:]}))
elif operation == "files":
    denied = []
    for path in paths:
        try:
            open(path, "rb").read(1); denied.append(False)
        except OSError:
            denied.append(True)
    print(json.dumps({"denied": denied, "socket": not os.path.exists("/var/run/docker.sock")}))
elif operation == "readonly":
    blocked = []
    for name in ("/app/source-test", "/etc/source-test", "/data/source-test"):
        try:
            open(name, "xb").write(b"invented"); blocked.append(False)
        except OSError:
            blocked.append(True)
    open("/tmp/allowed", "xb").write(b"invented")
    print(json.dumps({"blocked": blocked, "tmp_writable": True}))
elif operation == "pids":
    children = []
    try:
        for _ in range(64):
            pid = os.fork()
            if pid == 0:
                time.sleep(30); os._exit(0)
            children.append(pid)
    except OSError:
        print(json.dumps({"limited": True}))
    else:
        print(json.dumps({"limited": False}))
    finally:
        for pid in children:
            os.kill(pid, 9); os.waitpid(pid, 0)
elif operation == "memory":
    held = []
    while True:
        held.append(bytearray(8 * 1024 * 1024))
elif operation == "cpu":
    while True:
        pass
elif operation in ("stdout", "stderr"):
    stream = sys.stdout.buffer if operation == "stdout" else sys.stderr.buffer
    while True:
        stream.write(b"x" * 8192); stream.flush()
elif operation == "output_race":
    sys.stdout.buffer.write(b"x" * (4 + 4096 + 4194304 + 65536))
    sys.stdout.buffer.flush()
    os._exit(0)
elif operation == "descendant":
    if os.fork() == 0:
        time.sleep(30); os._exit(0)
    time.sleep(20)
else:
    time.sleep(20)
'''


def docker(*args, timeout=60):
    result = subprocess.run(['docker', *args], capture_output=True, timeout=timeout)
    if result.returncode:
        raise AssertionError('Synthetic Docker operation failed')
    return result.stdout


@unittest.skipUnless(OPT_IN, 'Real contained launcher acceptance required')
class Imp007gContainmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.child_image = os.environ['KURAFOLIO_LAUNCHER_CHILD_IMAGE']
        if not cls.child_image.startswith('sha256:'):
            cls.child_image = 'sha256:' + cls.child_image
        isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION')
        if not isolation:
            raise AssertionError('KURAFOLIO_TEST_ISOLATION is required')
        cls.isolation = isolation
        cls.directory = tempfile.TemporaryDirectory(prefix=isolation + '-containment-')
        cls.addClassCleanup(cls.directory.cleanup)
        context = Path(cls.directory.name)
        (context / 'probe.py').write_text(PROBE)
        tag = isolation + ':acceptance-base'
        cls.probe = isolation + ':acceptance-probe'
        docker('tag', cls.child_image, tag)
        cls.addClassCleanup(docker, 'image', 'rm', '-f', tag)
        (context / 'Dockerfile').write_text('FROM ' + tag + '\nCOPY probe.py /probe.py\n')
        docker('build', '--network', 'none', '-t', cls.probe, str(context))
        cls.image = json.loads(docker('image', 'inspect', '--format', '{{json .Id}}', cls.probe))
        cls.engine = DockerEngine()
        cls.addClassCleanup(docker, 'image', 'rm', '-f', cls.image)

    def run_probe(self, operation, *, paths=None, reference=None, cancel_after=10):
        labels = (('kurafolio.launcher.instance', str(uuid.uuid4())),
                  ('kurafolio.launcher.nonce', secrets.token_hex(32)),
                  ('kurafolio.launcher.fence', str(uuid.uuid4().int % 100000 + 1)))
        entry = ('/usr/bin/env', '-i', *ENVIRONMENT, 'python3', '/probe.py')
        engine_id = self.engine.create(reference=reference or self.image, labels=labels, entry=entry)
        self.addCleanup(lambda: self.engine.remove(engine_id))
        frame = operation.encode() + b'\n' + json.dumps({'paths': paths or []}).encode()
        return engine_id, self.engine.start(engine_id, frame, execution_limit=cancel_after)

    def test_a07_29_effective_denials_and_missing_control(self):
        """A07-29; AC-IMP-007G-01, AC-IMP-007G-06: effective engine denials and missing control."""
        engine_id, run = self.run_probe('inspect')
        self.assertIsNone(run.outcome)
        value = json.loads(run.output)
        self.assertEqual((10001, 10001), (value['uid'], value['gid']))
        self.assertEqual({
            'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8',
            'LC_ALL': 'C.UTF-8', 'TZ': 'UTC', 'HOME': '/nonexistent',
            'PYTHONDONTWRITEBYTECODE': '1', 'PYTHONHASHSEED': '0',
            'PYTHONUNBUFFERED': '1',
        }, value['environment'])
        self.assertEqual(([2, 2], [64, 64], [0, 0]),
                         (value['cpu'], value['nofile'], value['core']))
        self.assertEqual([False, False], value['sockets'])
        self.assertEqual((0, 1), (value['cap_effective'], value['no_new_privs']))
        config = json.loads(docker('inspect', engine_id))[0]
        host = config['HostConfig']
        self.assertTrue(host['ReadonlyRootfs'])
        self.assertEqual(('none', 'none'), (host['NetworkMode'], host['IpcMode']))
        self.assertEqual(['ALL'], host['CapDrop'])
        self.assertIn('no-new-privileges', host['SecurityOpt'])
        self.assertEqual((268435456, 268435456, 1000000000, 16),
                         (host['Memory'], host['MemorySwap'], host['NanoCpus'], host['PidsLimit']))
        self.assertEqual('10001:10001', config['Config']['User'])
        self.assertEqual({'/tmp': 'rw,noexec,nosuid,nodev,size=33554432,uid=10001,gid=10001'},
                         host['Tmpfs'])
        self.assertFalse(host.get('Binds'))
        self.assertFalse(config['Mounts'])
        _, run = self.run_probe('network')
        value = json.loads(run.output)
        self.assertEqual([True, True, True], value['denied'])
        self.assertIn([1, 'lo'], value['interfaces'])
        self.assertEqual([], value['routes'])
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-host-') as temporary:
            canary = Path(temporary) / 'canary'
            canary.write_text('invented')
            _, run = self.run_probe('files', paths=[str(canary)])
            self.assertEqual({'denied': [True], 'socket': True}, json.loads(run.output))
            _, run = self.run_probe('readonly')
            self.assertEqual({'blocked': [True, True, True], 'tmp_writable': True},
                             json.loads(run.output))
        # API (web) and worker compose services do not mount the Docker socket; launcher does.
        def service_block(text, name):
            lines = text.splitlines()
            start = next(index for index, line in enumerate(lines) if line == '  ' + name + ':')
            block = []
            for line in lines[start + 1:]:
                if line and not line.startswith('    '):
                    break
                block.append(line)
            return '\n'.join(block)
        compose = (ROOT / 'compose.yaml').read_text()
        ingestion = (ROOT / 'compose.ingestion.yaml').read_text()
        for service in ('web', 'worker'):
            self.assertNotIn('docker.sock', service_block(compose, service), service)
        self.assertNotIn('docker.sock', service_block(ingestion, 'import-worker'))
        self.assertIn('docker.sock', service_block(ingestion, 'import-launcher'))
        # A missing readiness control is refused with native_readiness_failed.
        receipt = {
            'ok': True, 'instance_id': INSTANCE, 'credential_epoch': '1',
            'runtime_profile_digest': activation_inputs.runtime_profile_digest(),
            'image_digests': [self.child_image.removeprefix('sha256:')],
            'controls': dict.fromkeys(('network', 'read_only_root', 'user', 'capabilities',
                'no_new_privileges', 'ipc', 'pids', 'memory', 'cpu_quota', 'cpu_time',
                'nofile', 'core', 'tmpfs', 'environment', 'docker_socket', 'output_limits',
                'wall_clock', 'descendants'), 'verified'),
        }
        activation_inputs.check_receipt(receipt, instance_id=INSTANCE, credential_epoch='1',
                                        image_digests={self.child_image.removeprefix('sha256:')})
        missing = dict(receipt, controls={k: v for k, v in receipt['controls'].items()
                                          if k != 'docker_socket'})
        with self.assertRaises(IngestionError) as caught:
            activation_inputs.check_receipt(missing, instance_id=INSTANCE,
                                            credential_epoch='1',
                                            image_digests={self.child_image.removeprefix('sha256:')})
        self.assertEqual('native_readiness_failed', caught.exception.code)

    def test_a07_30_measured_limits_descendants_and_cancel(self):
        """A07-30; AC-IMP-007G-01, AC-IMP-007G-06: measured limits, descendants, cleanup and cancel."""
        for operation, outcome in (('memory', 'resource_exit'), ('cpu', 'resource_exit'),
                                   ('stdout', 'output_limit'), ('stderr', 'output_limit')):
            with self.subTest(operation=operation):
                started = time.monotonic()
                engine_id, run = self.run_probe(operation)
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual(outcome, run.outcome)
                self.assertTrue(self.engine.remove(engine_id))
                self.assertIsNone(self.engine.inspect(engine_id))
        # Wall clock limit is 10 seconds.
        started = time.monotonic()
        _, run = self.run_probe('descendant', cancel_after=10)
        self.assertEqual('wall_limit', run.outcome)
        self.assertLess(time.monotonic() - started, 15)
        # stderr boundary literal 65536 bytes.
        collector = ChildOutputCollector()
        collector.stderr(b'x' * 65536)
        self.assertFalse(collector.stderr_overflow)
        self.assertEqual(65536, collector.stderr_bytes)
        collector.stderr(b'x')
        self.assertTrue(collector.stderr_overflow)
        self.assertEqual(65537, collector.stderr_bytes)
        # PID limit 16 stops a fork bomb.
        _, run = self.run_probe('pids')
        self.assertIsNone(run.outcome)
        self.assertTrue(json.loads(run.output)['limited'])
        # Cancelling/removing one exact engine id leaves an unrelated container intact.
        target, _ = self.run_probe('descendant')
        unrelated, _ = self.run_probe('descendant')
        self.assertTrue(self.engine.remove(target))
        self.assertIsNone(self.engine.inspect(target))
        self.assertIsNotNone(self.engine.inspect(unrelated))
        self.assertTrue(self.engine.remove(unrelated))

    def test_a07_30_output_limit_races_child_exit(self):
        """A07-30; AC-IMP-007G-01, AC-IMP-007G-06: output overflow wins over a racing child exit."""
        _, run = self.run_probe('output_race')
        self.assertEqual('output_limit', run.outcome)
        self.assertTrue(run.overflow)
        self.assertIsNone(run.output)

    @staticmethod
    def _marked_bull(marker):
        import csv
        import io
        raw = (ROOT / 'examples/data/bull-orders.csv').read_text()
        reader = csv.DictReader(io.StringIO(raw))
        rows = list(reader)
        rows[0]['MESSAGE'] = marker
        rows[0]['ORDER_NUMBER'] = marker + '-FILENAME'
        rows[0]['ADDRESS'] = marker + '-COMMENT'
        rows[0]['TRANSACTION_ID'] = marker + '-ARCHIVE'
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=reader.fieldnames)
        writer.writeheader()
        writer.writerows(rows)
        return stream.getvalue().encode()

    def _profiles(self, directory):
        descriptors = builtin_descriptors(
            package_distribution='kurafolio', package_version='0.1.0',
            artifact_sha256='1' * 64, execution_image_digest=self.child_image.removeprefix('sha256:'),
            entry_point_target='kurafolio.ingestion.runner_child:main')
        descriptor = next(item for item in descriptors if item.provider_id == 'bullbitcoin')
        body = {'version': 1, 'installation_id': installation_id(descriptor),
                'image_digest': self.child_image.removeprefix('sha256:'),
                'wrapper_sha256': '3' * 64, 'distribution': 'kurafolio',
                'entry_point': 'kurafolio.ingestion.runner_child:main',
                'projection': 'parser2-minimal-v1',
                'format_versions': ['bullbitcoin-orders-utc-v1'],
                'identity_policy': 'provider_scoped_stable'}
        body['profile_digest'] = digest(body)
        profiles = directory / 'profiles.json'
        profiles.write_text(json.dumps([body]))
        os.chmod(profiles, 0o600)
        journal = directory / 'journal'
        journal.mkdir(mode=0o700)
        peers = make_peers(directory, ('api', 'worker'))
        ca, cert, key, dns = peers['worker']
        tls = PeerTLS(ca, cert, key, dns, INSTANCE, 'api')
        config = LauncherConfig(instance_id=INSTANCE, credential_epoch='1',
                                bind_address='127.0.0.1', bind_port=1,
                                journal_directory=journal, server_tls=tls,
                                profiles_file=profiles)
        return descriptor, body, config

    @staticmethod
    def _metadata(context_bytes, raw, *, job=None, member=None, fence=None, profile=None,
                  image=None, instance=INSTANCE, epoch='1', nonce=None, extra=None):
        context_value = json.loads(context_bytes)
        value = {'version': 1, 'operation': 'start',
                 'job_id': job or context_value['job_id'],
                 'member_id': member or context_value['member_id'],
                 'fence': fence or context_value['fence'],
                 'instance_id': instance, 'realm_digest': 'a' * 64, 'credential_epoch': epoch,
                 'installation_id': profile['installation_id'],
                 'image_digest': image or profile['image_digest'],
                 'wrapper_profile_digest': profile['profile_digest'],
                 'format_version': 'bullbitcoin-orders-utc-v1',
                 'context_sha256': sha256(context_bytes), 'context_bytes': len(context_bytes),
                 'raw_sha256': sha256(raw), 'raw_bytes': len(raw),
                 'deadline': {'tag': 'instant',
                              'token': (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(timespec='seconds'),
                              'zone': None, 'fractional_digits': 0},
                 'nonce': nonce or secrets.token_hex(32)}
        if extra:
            value.update(extra)
        return validate(value, 'LaunchStart')

    def test_a07_31_peer_launch_replay_and_journal(self):
        """A07-31; AC-IMP-007G-01, AC-IMP-007G-06: wrong bindings, peer, replay and content-free journal."""
        # Exact peer/mTLS certificate validation rejects wrong DNS and wrong role URI.
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as temporary:
            directory = Path(temporary)
            peers = make_peers(directory, ('api', 'worker', 'intruder'))
            ca, cert, key, dns = peers['worker']
            peer = PeerTLS(ca, cert, key, dns, INSTANCE, 'api')

            class FakeTLS:
                def __init__(self, server_dns, role):
                    self.cert = {'subjectAltName': (
                        ('DNS', server_dns),
                        ('URI', 'urn:wealth-ledger:instance:' + INSTANCE + ':peer:' + role))}
                def version(self):
                    return 'TLSv1.3'
                def getpeercert(self):
                    return self.cert

            peer.verify_peer(FakeTLS(dns, 'api'))
            for wrong in (FakeTLS('other.ingestion.test', 'api'),
                          FakeTLS(dns, 'worker'), FakeTLS(dns, 'intruder')):
                with self.assertRaises(IngestionError) as caught:
                    peer.verify_peer(wrong)
                self.assertEqual('import_runner_unavailable', caught.exception.code)
            # Real TLS 1.3 handshake with the wrong client role URI is rejected by verify_peer.
            listener = socket.socket()
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            port = listener.getsockname()[1]
            rejected = []
            server_context = PeerTLS(ca, cert, key, peers['api'][3], INSTANCE, 'api').context(server=True)

            def serve():
                try:
                    raw_sock, _ = listener.accept()
                    with server_context.wrap_socket(raw_sock, server_side=True) as tls:
                        try:
                            peer.verify_peer(tls)
                            rejected.append('accepted')
                        except IngestionError as error:
                            rejected.append(error.code)
                except Exception as error:
                    rejected.append(type(error).__name__)

            thread = threading.Thread(target=serve)
            thread.start()
            intruder_ca, intruder_cert, intruder_key, _ = peers['intruder']
            client_context = PeerTLS(intruder_ca, intruder_cert, intruder_key, dns, INSTANCE, 'worker').context()
            with socket.create_connection(('127.0.0.1', port), timeout=5) as raw_client:
                try:
                    with client_context.wrap_socket(raw_client, server_hostname=dns) as tls:
                        tls.read(1)
                except (ssl.SSLError, OSError):
                    pass
            thread.join(timeout=5)
            listener.close()
            self.assertEqual(['import_runner_unavailable'], rejected)
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-launch-') as temporary:
            directory = Path(temporary)
            response = json.loads((ROOT / 'tests/fixtures/ingestion/oracle.json').read_text())
            marker = 'FORBIDDEN_CHILD_CANARY_31'
            raw = self._marked_bull(marker)
            descriptor, profile, config = self._profiles(directory)
            binding = {'evidence_at': '2026-02-02T13:00:00+00:00', 'source_reference': str(uuid.uuid4()),
                       'account_alias': 'demo-exchange', 'source_timezone': None,
                       'format_selection': 'bullbitcoin-orders-utc-v1',
                       'revisions': [], 'scope_revisions': []}
            context = encode(validate({
                'version': 1, 'job_id': str(uuid.uuid4()), 'member_id': str(uuid.uuid4()),
                'fence': '1', 'installation_id': profile['installation_id'],
                'image_digest': profile['image_digest'],
                'wrapper_profile_digest': profile['profile_digest'],
                'format_version': 'bullbitcoin-orders-utc-v1', 'payload_kind': 'parser_v2',
                'parser_context': binding}, 'ParserChildContext'))
            launcher = Launcher(config, self.engine)
            self.addCleanup(launcher.stop)
            good = self._metadata(context, raw, profile=profile)
            # Wrong binding fields are refused before any container starts.
            for change, code in (
                    ({'context_sha256': '0' * 64}, 'import_invalid'),
                    ({'raw_sha256': '0' * 64}, 'import_invalid'),
                    ({'instance_id': str(uuid.uuid4())}, 'import_stale'),
                    ({'credential_epoch': '2'}, 'credentials_changed'),
                    ({'image_digest': 'f' * 64}, 'import_evidence_unsupported'),
                    ({'wrapper_profile_digest': 'f' * 64}, 'import_evidence_unsupported'),
                    ({'format_version': 'unknown-format'}, 'import_evidence_unsupported')):
                bad = dict(good, **change)
                with self.subTest(field=next(iter(change))):
                    with self.assertRaises(IngestionError) as caught:
                        launcher.start(bad, context, raw)
                    self.assertEqual(code, caught.exception.code)
            with self.assertRaises(IngestionError) as caught:
                launcher.start(dict(good, extra='arbitrary'), context, raw)
            self.assertEqual('import_invalid', caught.exception.code)
            # Arbitrary flags/paths and absent registry images never pull or build.
            engine = DockerEngine()
            for label in (('kurafolio.launcher.fence', 'x y'), ('kurafolio.launcher.fence', '../../etc')):
                with self.assertRaises(EngineError) as caught:
                    engine.create(reference=self.image, labels=(label,), entry=ENTRY)
                self.assertEqual('import_invalid', caught.exception.code)
            with self.assertRaises(EngineError) as caught:
                engine.create(reference='docker.io/library/x:latest', labels=(('a', 'b'),), entry=ENTRY)
            self.assertEqual('import_invalid', caught.exception.code)
            images_before = docker('image', 'ls', '--quiet', '--no-trunc')
            with self.assertRaises(EngineError) as caught:
                engine.create_local(reference='docker.io/library/docker@sha256:' + '0' * 64,
                                    labels=(('kurafolio.launcher.fence', '1'),), entry=ENTRY)
            self.assertEqual('import_runner_unavailable', caught.exception.code)
            self.assertEqual(sorted(images_before.splitlines()), sorted(docker('image', 'ls', '--quiet', '--no-trunc').splitlines()))
            # Valid start, same job/fence/nonce replay returns the same launch; a changed nonce conflicts.
            status = launcher.start(good, context, raw)
            handle = status['handle']
            self.assertEqual(status, launcher.start(good, context, raw))
            changed_nonce = dict(good, nonce=secrets.token_hex(32))
            with self.assertRaises(IngestionError) as caught:
                launcher.start(changed_nonce, context, raw)
            self.assertEqual('import_conflict', caught.exception.code)
            request = {'version': 1, 'operation': 'status',
                       'instance_id': INSTANCE, 'realm_digest': 'a' * 64,
                       'credential_epoch': '1', 'job_id': good['job_id'],
                       'member_id': good['member_id'], 'fence': good['fence'],
                       'handle': handle, 'include_result': True}
            deadline = time.monotonic() + 30
            frame = None
            while time.monotonic() < deadline:
                now_status, frame = launcher.control(validate(request, 'LaunchControl'))
                if now_status['state'] == 'result_ready' and frame is not None:
                    break
                if now_status['state'] == 'failed':
                    self.fail('child failed: ' + str(now_status))
                time.sleep(0.2)
            self.assertIsNotNone(frame)
            header, payload = unpack_result(frame, {
                'job_id': good['job_id'], 'member_id': good['member_id'], 'fence': '1',
                'installation_id': profile['installation_id'],
                'image_digest': profile['image_digest'],
                'wrapper_profile_digest': profile['profile_digest'],
                'raw_sha256': sha256(raw), 'context_sha256': sha256(context),
                'payload_kind': 'parser_v2', 'handle': handle})
            self.assertEqual('parser_v2', header['payload_kind'])
            # Substituted output frames with wrong binding or altered bytes are refused.
            bad_header = dict(header, job_id=str(uuid.uuid4()), handle=handle)
            with self.assertRaises(IngestionError) as caught:
                unpack_result(pack_result(bad_header, payload, child=False), {
                    'job_id': good['job_id'], 'member_id': good['member_id'], 'fence': '1',
                    'installation_id': profile['installation_id'],
                    'image_digest': profile['image_digest'],
                    'wrapper_profile_digest': profile['profile_digest'],
                    'raw_sha256': sha256(raw), 'context_sha256': sha256(context),
                    'payload_kind': 'parser_v2', 'handle': handle})
            self.assertEqual('import_invalid', caught.exception.code)
            # Wrong controls for another job/handle/member are denied without touching this child.
            for change, code in (
                    ({'job_id': str(uuid.uuid4())}, 'not_found'),
                    ({'member_id': str(uuid.uuid4())}, 'authentication_required'),
                    ({'handle': 'f' * 64}, 'authentication_required')):
                with self.assertRaises(IngestionError) as caught:
                    launcher.control(validate(dict(request, include_result=False, **change), 'LaunchControl'))
                self.assertEqual(code, caught.exception.code)
            self.assertIsNotNone(self.engine.inspect(launcher.journal.get(good['job_id'], '1').engine_id))
            # Journal bytes never contain raw, canary or financial values.
            for file in config.journal_directory.rglob('*'):
                if file.is_file():
                    data = file.read_bytes()
                    self.assertNotIn(marker.encode(), data)
                    self.assertNotIn(raw, data)
                    self.assertNotIn(b'0.004', data)
            launcher.control(validate({**request, 'operation': 'cancel',
                                       'include_result': False}, 'LaunchControl'))
            launcher.control(validate({**request, 'operation': 'forget',
                                       'include_result': False}, 'LaunchControl'))
            self.assertEqual([], launcher.journal.records())

    def test_a07_26_contained_child_log_has_no_financial_bytes(self):
        """A07-26; AC-IMP-007G-01, AC-IMP-007G-06: child logs carry no raw or financial canaries."""
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-logs-') as temporary:
            directory = Path(temporary)
            marker = 'FORBIDDEN_CONTAINED_LOG_CANARY_26'
            raw = self._marked_bull(marker)
            descriptor, profile, config = self._profiles(directory)
            binding = {'evidence_at': '2026-02-02T13:00:00+00:00', 'source_reference': str(uuid.uuid4()),
                       'account_alias': 'demo-exchange', 'source_timezone': None,
                       'format_selection': 'bullbitcoin-orders-utc-v1',
                       'revisions': [], 'scope_revisions': []}
            context = encode(validate({
                'version': 1, 'job_id': str(uuid.uuid4()), 'member_id': str(uuid.uuid4()),
                'fence': '1', 'installation_id': profile['installation_id'],
                'image_digest': profile['image_digest'],
                'wrapper_profile_digest': profile['profile_digest'],
                'format_version': 'bullbitcoin-orders-utc-v1', 'payload_kind': 'parser_v2',
                'parser_context': binding}, 'ParserChildContext'))
            launcher = Launcher(config, self.engine)
            self.addCleanup(launcher.stop)
            meta = self._metadata(context, raw, profile=profile)
            records = []

            class Capture(logging.Handler):
                def emit(self, record):
                    records.append(record)
            capture = Capture(logging.DEBUG)
            logger = logging.getLogger('kurafolio')
            level = logger.level
            logger.setLevel(logging.DEBUG)
            logger.addHandler(capture)
            try:
                status = launcher.start(meta, context, raw)
                handle = status['handle']
                request = {'version': 1, 'operation': 'status',
                           'instance_id': INSTANCE, 'realm_digest': 'a' * 64,
                           'credential_epoch': '1', 'job_id': meta['job_id'],
                           'member_id': meta['member_id'], 'fence': '1',
                           'handle': handle, 'include_result': True}
                deadline = time.monotonic() + 30
                frame = None
                while time.monotonic() < deadline:
                    now_status, frame = launcher.control(validate(request, 'LaunchControl'))
                    if now_status['state'] == 'result_ready' and frame is not None:
                        break
                    if now_status['state'] == 'failed':
                        self.fail('child failed: ' + str(now_status))
                    time.sleep(0.2)
                self.assertIsNotNone(frame)
                header, payload = unpack_result(frame, {
                    'job_id': meta['job_id'], 'member_id': meta['member_id'], 'fence': '1',
                    'installation_id': profile['installation_id'],
                    'image_digest': profile['image_digest'],
                    'wrapper_profile_digest': profile['profile_digest'],
                    'raw_sha256': sha256(raw), 'context_sha256': sha256(context),
                    'payload_kind': 'parser_v2', 'handle': handle})
                self.assertEqual('parser_v2', header['payload_kind'])
            finally:
                logger.removeHandler(capture)
                logger.setLevel(level)
            surfaces = [record.getMessage().encode() for record in records]
            for file in config.journal_directory.rglob('*'):
                if file.is_file():
                    surfaces.append(file.read_bytes())
            for surface in surfaces:
                self.assertNotIn(marker.encode(), surface)
                self.assertNotIn(raw, surface)
                self.assertNotIn(b'order_id', surface)
            launcher.control(validate({**request, 'operation': 'cancel',
                                       'include_result': False}, 'LaunchControl'))
            launcher.control(validate({**request, 'operation': 'forget',
                                       'include_result': False}, 'LaunchControl'))


if __name__ == '__main__':
    unittest.main()
