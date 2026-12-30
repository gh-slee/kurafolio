"""AC-IMP-007S input, CLI and operator documentation checks."""
from contextlib import redirect_stderr
from datetime import datetime, timezone
import hashlib
import importlib.util
import io
import json
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from kurafolio.ingestion import activation_inputs as inputs, codec
from kurafolio.ingestion.runtime_profile import CONTROLS
from kurafolio.web_v2.__main__ import main, parser
from kurafolio.web_v2.config import private_bytes
from kurafolio.web_v2.operator import OperatorError

INSTALLATION = '6f815567d19733df633930eb3859ed4d196a6c7752ae0962bc6ee44368a1e6af'
PROFILE_DIGEST = 'e061d39572c0e375371e91935a07635d5e9039463a82f0fe573ae04136d5884e'
CATALOG_DIGEST = 'ad918b8dbf501bca55d10a195f4b05a1565930e12b6a0aea194b0103ab59a878'
RUNTIME_DIGEST = 'c145b9dd96ceb96f8fcdcc9ead48b7a08941e0bdca6267f302f2a263650e6bfb'
INSTANCE = '70000000-0000-4000-8000-0000000000aa'
WORKER = '70000000-0000-4000-8000-0000000000bb'
PEER = 'urn:wealth-ledger:instance:70000000-0000-4000-8000-0000000000aa:peer:worker'
NIL = '00000000-0000-0000-0000-000000000000'
FLAGS = ('secret-file', 'runtime-role', 'identity-role', 'worker-role', 'market-role', 'key-file',
         'wrapper-profiles-file', 'instance-id', 'worker-id', 'credential-epoch',
         'native-readiness-file')


def profile(**changes):
    data = dict(version=1, installation_id=INSTALLATION, image_digest='b'*64, wrapper_sha256='3'*64,
                distribution='synthetic-import-tests', entry_point='kurafolio.source_builtin:registrations',
                projection='parser2-minimal-v1', format_versions=['synthetic-csv-v1'],
                identity_policy='snapshot_semantic') | changes
    return data | {'profile_digest': codec.digest(data)}


def receipt(at, **changes):
    token = at.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    return dict(version=1, instance_id=INSTANCE, credential_epoch='1', runtime_profile_digest=RUNTIME_DIGEST,
                image_digests=['b'*64], engine=dict(version='29.6.1', os='linux', architecture='amd64'),
                controls=dict.fromkeys(CONTROLS, 'verified'), ok=True,
                checked_at=dict(tag='instant', token=token, zone=None, fractional_digits=6)) | changes


def private_file(path, raw):
    path.touch(mode=0o600)
    path.write_bytes(raw)
    return path


class ActivationInputTests(unittest.TestCase):
    def test_ac_imp_007s_01_runtime_profile_independent_preimage(self):
        """AC-IMP-007S-01: launcher profile digest has a literal oracle."""
        environment = ['PATH=/usr/local/bin:/usr/bin:/bin', 'LANG=C.UTF-8', 'LC_ALL=C.UTF-8',
                       'TZ=UTC', 'HOME=/nonexistent', 'PYTHONDONTWRITEBYTECODE=1',
                       'PYTHONHASHSEED=0', 'PYTHONUNBUFFERED=1']
        preimage = {
            'version': 1,
            'profile': ['--user', '10001:10001', '--read-only', '--cap-drop', 'ALL',
                        '--security-opt', 'no-new-privileges', '--network', 'none', '--ipc', 'none',
                        '--tmpfs', '/tmp:rw,noexec,nosuid,nodev,size=33554432,uid=10001,gid=10001',
                        '--memory', '268435456', '--memory-swap', '268435456', '--cpus', '1',
                        '--pids-limit', '16', '--ulimit', 'cpu=2:2', '--ulimit', 'nofile=64:64',
                        '--ulimit', 'core=0:0', '-i'],
            'environment': environment,
            'entry': ['/usr/bin/env', '-i', *environment, 'python', '-I',
                      '/app/src/kurafolio/ingestion/runner_child.py'],
            'limits': dict(setup_seconds=30, execution_seconds=10, reap_seconds=5, join_seconds=2,
                           remove_seconds=5),
        }
        raw = json.dumps(preimage, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), RUNTIME_DIGEST)
        self.assertEqual(inputs.runtime_profile_digest(), RUNTIME_DIGEST)

    def test_ac_imp_007s_01_canonical_catalog_and_peer(self):
        """AC-IMP-007S-01: catalog bytes, ordering and worker URI SAN."""
        first, second = profile(), profile(installation_id='2'*64)
        raw, digest = inputs.wrapper_catalog([first])
        self.assertEqual(first['profile_digest'], PROFILE_DIGEST)
        self.assertEqual((len(raw), digest), (556, CATALOG_DIGEST))
        self.assertEqual(inputs.wrapper_catalog([first, second]), inputs.wrapper_catalog([second, first]))
        self.assertEqual(json.loads(inputs.wrapper_catalog([first, second])[0]), [second, first])
        self.assertEqual(inputs.worker_peer_identity(INSTANCE), PEER)

    def test_ac_imp_007s_02_rejects_oversized_canonical_catalog(self):
        """AC-IMP-007S-02: enforce the byte limit after canonical encoding."""
        profiles = [profile()]
        with patch.object(inputs.codec, 'encode', return_value=b'x' * 4194305):
            with self.assertRaisesRegex(ValueError, '^invalid_config$'):
                inputs.wrapper_catalog(profiles)

    def test_ac_imp_007s_02_invalid_profiles(self):
        """AC-IMP-007S-02: refuse invalid profiles before connecting."""
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / 'profiles.json'
            cases = ([profile(), profile()], [profile(), profile(image_digest='a'*64)],
                     [profile() | {'profile_digest': '0'*64}], [], b' '*65537)
            for index, case in enumerate(cases):
                with self.subTest(case=index), self.assertRaisesRegex(ValueError, '^invalid_config$'):
                    path.write_bytes(case if isinstance(case, bytes) else codec.encode(case))
                    inputs.read_activation_inputs(SimpleNamespace(wrapper_profiles_file=path), private_bytes)

    def test_ac_imp_007s_02_worker_and_receipt_refusals(self):
        """AC-IMP-007S-02: reject invalid worker identity or mismatched evidence."""
        for worker, epoch in ((WORKER, '0'), (WORKER, '01'), (WORKER, '1'*19), (NIL, '1')):
            with self.subTest(worker=worker, epoch=epoch), self.assertRaisesRegex(ValueError, '^invalid_input$'):
                inputs.check_worker(worker, epoch)
        valid = receipt(datetime.now(timezone.utc))
        expected = dict(instance_id=INSTANCE, credential_epoch='1', image_digests={'b'*64})
        inputs.check_receipt(valid | {'image_digests': ['a'*64, 'b'*64]}, **expected)
        for update in (dict(instance_id=WORKER), dict(credential_epoch='2'), dict(runtime_profile_digest='0'*64),
                       dict(image_digests=['a'*64]), dict(ok=False),
                       dict(controls=valid['controls'] | {'network': 'failed'})):
            with self.subTest(field=next(iter(update))), self.assertRaisesRegex(ValueError, '^native_readiness_failed$'):
                inputs.check_receipt(valid | update, **expected)

    @unittest.skipUnless(all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg')),
                         'Optional PostgreSQL libraries are required to build an engine without connecting')
    def test_ac_imp_007s_03_served_revision_and_wrong_profile(self):
        """AC-IMP-007S-03: only one inventory is served by the ingestion profile."""
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from kurafolio.persistence.ingestion_activation import INVENTORIES, activate_ingestion
        config = PostgresConfig('host=localhost port=5432 dbname=synthetic user=synthetic password=synthetic sslmode=disable')
        ingestion = Database(config, schema_mode='ingestion')
        self.addCleanup(ingestion.close)
        self.assertEqual(sorted(INVENTORIES), ['0009_market_prices', '0010_import_scale',
                                              '0011_competing_streams', '0012_market_fx'])
        self.assertEqual(ingestion.revision, '0012_market_fx')
        foundation = Database(config)
        self.addCleanup(foundation.close)
        with patch.object(foundation.engine, 'begin', side_effect=AssertionError('must not connect')), \
                self.assertRaisesRegex(ValueError, '^invalid_config$'):
            activate_ingestion(foundation, runtime_role=None, gateway_role=None, worker_role=None,
                               market_role=None, key_digest=None, catalog_bytes=None, catalog_digest=None, runtime_digest=None,
                               installation_ids=None, worker_id=None, peer_identity=None, credential_epoch=None,
                               readiness=None)

    def test_ac_imp_007s_05_cli_flags_and_refusal(self):
        """AC-IMP-007S-05: required inputs and bounded refusal output."""
        def argv(omit=None):
            return ['operator', 'activate-ingestion',
                    *(part for flag in FLAGS if flag != omit for part in ('--'+flag, 'synthetic'))]

        self.assertEqual(parser().parse_args(argv()).operation, 'activate-ingestion')
        for flag in FLAGS:
            with self.subTest(flag=flag), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                parser().parse_args(argv(flag))
            self.assertEqual(error.exception.code, 2)
        with patch('kurafolio.web_v2.operator.execute_command', side_effect=OperatorError('native_readiness_failed')), \
                redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(argv()), 2)
        self.assertEqual(json.loads(err.getvalue()), {'error': 'native_readiness_failed'})

    def test_ac_imp_007s_07_operator_documentation(self):
        """AC-IMP-007S-07: documented flags and transaction order."""
        docs = (Path(__file__).resolve().parents[1] / 'docs/web-v2-import-worker.md').read_text()
        section = docs.split('## Activate an instance', 1)[1].split('\n## ', 1)[0]
        self.assertIn('operator activate-ingestion', section)
        for flag in FLAGS:
            self.assertIn('--'+flag, section)
        headings = ['1. Verify', '2. Install', '3. Create', '4. Register', '5. Check', '6. Set']
        positions = [section.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))
