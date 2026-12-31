"""IMP-116 local image identity: host unit tests and isolated Docker acceptance."""
from contextlib import contextmanager, redirect_stdout
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid

from kurafolio.data_sources.catalog_v1 import verify_installation
from kurafolio.data_sources.compatibility_v1 import builtin_descriptors
from kurafolio.data_sources.contract_v1 import (
    Availability, CatalogSnapshot, ContractError, Definition, canonical, installation_id, primitive,
)
from kurafolio.ingestion import codec, launcher, readiness
from kurafolio.ingestion.activation_inputs import check_receipt
from kurafolio.ingestion.launcher_engine import DockerEngine, EngineError
from kurafolio.ingestion.runtime_profile import read_receipt, runtime_profile_digest
from kurafolio.ingestion.worker_config import ConfigError
from tests.test_ingestion_activation import FLAGS, private_file, profile
from tests import test_postgres_ingestion_activation as activation_harness

ROOT = Path(__file__).resolve().parents[1]
DOCKER = os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1'
POSTGRES = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
LABEL = 'kurafolio.test=imp-116'


def _command(*args, timeout=60):
    return subprocess.check_output(args, cwd=ROOT, timeout=timeout)


def _docker(*args, timeout=60):
    return _command('docker', *args, timeout=timeout)


def _isolation():
    name = os.environ['KURAFOLIO_TEST_ISOLATION']
    if not re.fullmatch(r'[a-z][a-z0-9-]{1,48}', name):
        raise ValueError('Use the claim isolation identifier')
    return name


def _ids(label):
    return set(_docker('ps', '--all', '--quiet', '--no-trunc', '--filter', 'label=' + label).split())


def _images():
    return sorted(_docker('image', 'ls', '--all', '--quiet', '--no-trunc').splitlines())


def _image_id(reference):
    return _docker('image', 'inspect', '--format', '{{.Id}}', reference).decode().strip()


def setUpModule():
    global _CHILD_IMAGE, _CONTEXT_MANIFEST
    if not DOCKER:
        return
    isolation = _isolation()
    tag = f'kurafolio-test-{isolation}:child'
    if _docker('image', 'ls', '--all', '--quiet', '--filter', 'reference=' + tag).strip():
        raise RuntimeError('Claim child tag already exists; refusing to reuse or overwrite it')
    work = ROOT / 'work'
    work.mkdir(exist_ok=True)
    directory = tempfile.TemporaryDirectory(prefix=isolation + '-child-', dir=work)
    unittest.addModuleCleanup(directory.cleanup)
    context = Path(directory.name) / 'context'
    _command(sys.executable, 'scripts/docker_context.py', '--output', str(context))
    _docker('build', '--label', LABEL, '--tag', tag, str(context), timeout=1800)
    _CHILD_IMAGE = _image_id(tag)
    unittest.addModuleCleanup(_docker, 'image', 'rm', _CHILD_IMAGE)
    _CONTEXT_MANIFEST = context / 'context-manifest.json'


def _source_descriptors(raw, image):
    manifest = json.loads(raw)
    return tuple(sorted(builtin_descriptors(
        package_distribution=manifest['package_distribution'],
        package_version=manifest['package_version'],
        artifact_sha256=hashlib.sha256(raw).hexdigest(),
        execution_image_digest=image.removeprefix('sha256:'),
        entry_point_target='kurafolio.source_builtin:registrations',
    ), key=installation_id))


class ConfigFixture:
    def configure(self, profiles, *, port=1):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.instance = str(uuid.uuid4())
        self.receipt = self.root / 'receipt.json'
        self.profiles = private_file(self.root / 'profiles.json', codec.encode(profiles))
        journal = self.root / 'journal'
        journal.mkdir(mode=0o700)
        tls = {key: str(private_file(self.root / key, b'')) for key in ('ca_file', 'cert_file', 'key_file')}
        self.config = private_file(self.root / 'launcher.json', codec.encode({
            'version': 1, 'instance_id': self.instance, 'credential_epoch': '1',
            'bind_address': '127.0.0.1', 'bind_port': port,
            'journal_directory': str(journal), 'profiles_file': str(self.profiles),
            'server_tls': {**tls, 'peer_dns': 'synthetic-worker'},
        }))

    def invoke(self, command):
        output = io.StringIO()
        args = [command, '--config', str(self.config)]
        if command == 'readiness':
            args.extend(('--output', str(self.receipt)))
        with redirect_stdout(output):
            code = launcher.main(args)
        return code, output.getvalue()


class ImageIdentityTests(ConfigFixture, unittest.TestCase):
    def test_ac_imp_116_01_existing_child_tag_is_not_reused(self):
        """AC-IMP-116-01: refuse stale evidence without modifying the existing tag."""
        with (patch(__name__ + '.DOCKER', True),
              patch.dict(os.environ, {'KURAFOLIO_TEST_ISOLATION': 'synthetic-identity'}),
              patch(__name__ + '._docker', return_value=b'image-id\n') as docker,
              patch(__name__ + '._command') as command):
            with self.assertRaisesRegex(RuntimeError, 'refusing to reuse or overwrite'):
                setUpModule()
            docker.assert_called_once_with('image', 'ls', '--all', '--quiet', '--filter',
                                           'reference=kurafolio-test-synthetic-identity:child')
            command.assert_not_called()

    def test_ac_imp_116_02_classic_and_containerd_inspect_shapes(self):
        """AC-IMP-116-02: inspect and resolve IDs without using RepoDigests."""
        for image, repo_digests in (('c' * 64, []), ('d' * 64, ['r@sha256:' + 'd' * 64])):
            with self.subTest(repo_digests=repo_digests):
                ref = 'sha256:' + image
                self.configure([profile(image_digest=image)])
                config = launcher.load_config(self.config)
                engine = DockerEngine()
                result = subprocess.CompletedProcess([], 0, json.dumps([
                    {'Id': ref, 'RepoDigests': repo_digests},
                ]).encode(), b'')
                with patch.object(engine, '_run', return_value=result) as run:
                    self.assertEqual(image, engine.image(ref))
                    service = launcher.Launcher(config, engine)
                    self.assertEqual({image: ref}, service._reference)
                    self.assertEqual({image: ref}, readiness.resolve_images(config, service.profiles, engine))
                    self.assertEqual([(['image', 'inspect', ref],)] * 3,
                                     [call.args for call in run.call_args_list])

    def test_ac_imp_116_03_repository_config_and_malformed_ids_are_refused(self):
        """AC-IMP-116-03: reject repository config and malformed local references."""
        self.configure([profile()])
        config = json.loads(self.config.read_bytes())
        self.config.write_bytes(codec.encode({**config, 'image_repository': 'synthetic/old'}))
        with self.assertRaises(ConfigError):
            launcher.load_config(self.config)
        with self.assertLogs('kurafolio.launcher', 'ERROR') as logs:
            self.assertEqual((2, ''), self.invoke('check'))
        self.assertIn('launcher_refused code=invalid_config', logs.output[0])
        engine = DockerEngine()
        with patch.object(engine, '_run') as run:
            for ref in ('SHA256:' + 'a' * 64, 'sha256:' + 'a' * 63):
                with self.subTest(ref=ref), self.assertRaisesRegex(EngineError, '^import_invalid$'):
                    engine.image(ref)
            run.assert_not_called()

    def test_ac_imp_116_04_runtime_profile_digest_is_unchanged(self):
        """AC-IMP-116-04: runtime profile digest has the approved literal value."""
        self.assertEqual('c145b9dd96ceb96f8fcdcc9ead48b7a08941e0bdca6267f302f2a263650e6bfb',
                         runtime_profile_digest())


class DockerFixture(ConfigFixture):
    def setUp(self):
        super().setUp()
        self.isolation = _isolation()
        self.port = int(os.environ['KURAFOLIO_TEST_PORT']) + 1
        self.tag = f'kurafolio-test-{self.isolation}:child'
        self.image = _CHILD_IMAGE
        self.assertRegex(self.image, r'^sha256:[0-9a-f]{64}$')
        self.assertEqual(self.image, _image_id(self.tag))
        self.assertEqual(self.image, _image_id(self.image))
        self.assertEqual(LABEL.split('=')[1], _docker('image', 'inspect', '--format',
                         '{{index .Config.Labels "kurafolio.test"}}', self.image).decode().strip())
        self.digest = self.image.removeprefix('sha256:')
        self.configure([profile(image_digest=self.digest)], port=self.port)
        self.artifact = self.root / 'source-content.json'
        with self.catalog_cleanup_checked():
            _command(sys.executable, 'scripts/postgres.py', 'test-source-artifact',
                     '--image', self.image, '--context-manifest', str(_CONTEXT_MANIFEST),
                     '--output', str(self.artifact))
        self.descriptors = _source_descriptors(self.artifact.read_bytes(), self.image)

    def track_launchers(self):
        for service in ('launcher', 'readiness'):
            label = f'kurafolio.{service}.instance={self.instance}'
            self.addCleanup(self.assert_containers_removed, label)

    def assert_containers_removed(self, label):
        remaining = _ids(label)
        if remaining:
            _docker('rm', '--force', *(value.decode() for value in sorted(remaining)))
        self.assertEqual(set(), remaining, 'Production-created containers were not removed')

    @contextmanager
    def catalog_cleanup_checked(self):
        label = 'kurafolio.test=source-content-proof'
        before = _ids(label)
        try:
            yield
        finally:
            self.assertEqual(set(), _ids(label) - before)

    @contextmanager
    def no_image_changes(self):
        before = _images()
        try:
            yield
        finally:
            self.assertEqual(before, _images())

    def check_readiness(self):
        code, output = self.invoke('readiness')
        self.assertEqual(0, code, output)
        receipt = read_receipt(self.receipt)
        self.assertEqual([self.digest], receipt['image_digests'])
        check_receipt(receipt, instance_id=self.instance, credential_epoch='1',
                      image_digests=[self.digest])


@unittest.skipUnless(DOCKER, 'Opt-in local child image identity acceptance')
class DockerImageIdentityTests(DockerFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.track_launchers()

    def test_ac_imp_116_01_catalog_proof_launcher_check_and_readiness(self):
        """AC-IMP-116-01: prove and check the same source-only child, then probe it."""
        raw = self.artifact.read_bytes()
        with self.catalog_cleanup_checked():
            for descriptor in self.descriptors:
                proof = verify_installation(descriptor, raw, image_root='/app/src')
                self.assertEqual(self.digest, proof.execution_image_digest)
        service = launcher.Launcher(launcher.load_config(self.config))
        self.assertEqual({self.digest: self.image}, service._reference)
        code, output = self.invoke('check')
        self.assertEqual(0, code, output)
        check = json.loads(output)
        self.assertEqual((self.digest, self.image, self.digest, 'none', True, '10001:10001'),
                         tuple(check[key] for key in ('image_digest', 'reference', 'image_id',
                                                      'network', 'readonly', 'user')))
        self.assertEqual(1, len(output.splitlines()))
        self.check_readiness()

    def test_ac_imp_116_03_absent_image_refuses_all_paths_without_pull(self):
        """AC-IMP-116-03: the absent ID never triggers a pull or a receipt."""
        absent = uuid.uuid4().hex + uuid.uuid4().hex
        ref = 'sha256:' + absent
        self.configure([profile(image_digest=absent)], port=self.port)
        self.track_launchers()
        with self.no_image_changes(), self.catalog_cleanup_checked():
            with self.assertRaisesRegex(EngineError, '^import_runner_unavailable$'):
                launcher.Launcher(launcher.load_config(self.config))
            with self.assertLogs('kurafolio.launcher', 'ERROR') as logs:
                self.assertEqual((2, ''), self.invoke('check'))
            self.assertIn('launcher_refused code=import_runner_unavailable', logs.output[0])
            with self.assertLogs('kurafolio.launcher.readiness', 'ERROR') as logs:
                self.assertEqual((2, ''), self.invoke('readiness'))
            self.assertIn('readiness_refused code=image_unavailable', logs.output[0])
            self.assertFalse(self.receipt.exists())
            with self.assertRaises(ContractError):
                verify_installation(replace(self.descriptors[0], execution_image_digest=absent),
                                    self.artifact.read_bytes(), image_root='/app/src')
            engine = DockerEngine()
            results = []
            run = engine._run

            def observe(args, **kwargs):
                result = run(args, **kwargs)
                results.append(result)
                return result

            with patch.object(engine, '_run', side_effect=observe):
                for create in (engine.create, engine.create_local):
                    with self.assertRaisesRegex(EngineError, '^import_runner_unavailable$'):
                        create(reference=ref, labels=(('kurafolio.launcher.instance', self.instance),))
                    if b'Unable to find image' in results[-1].stderr:
                        self.fail('Docker attempted to pull a missing bare image ID; stop')

    def test_ac_imp_116_03_moved_tag_and_wrong_artifact_cannot_redirect_proof_or_run(self):
        """AC-IMP-116-03: moved tags cannot select different image content."""
        other = f'kurafolio-test-{self.isolation}:mismatch'
        context = self.root / 'mismatch'
        context.mkdir()
        (context / 'marker').write_text('synthetic mismatch\n')
        (context / 'Dockerfile').write_text('FROM scratch\nCOPY marker /app/src/kurafolio/wrong\n')
        _docker('build', '--network', 'none', '--label', LABEL, '--tag', other, str(context))
        wrong = _image_id(other)
        self.addCleanup(_docker, 'image', 'rm', wrong)
        self.assertNotEqual(self.image, wrong)
        @contextmanager
        def moved_tag():
            _docker('tag', wrong, self.tag)
            try:
                yield
            finally:
                _docker('tag', self.image, self.tag)

        with self.no_image_changes(), self.catalog_cleanup_checked(), moved_tag():
            self.assertEqual(wrong, _image_id(self.tag))
            created = []
            create = DockerEngine.create

            def observe(engine, **kwargs):
                engine_id = create(engine, **kwargs)
                created.append((kwargs['reference'], _docker('container', 'inspect', '--format',
                                '{{.Image}}', engine_id).decode().strip()))
                return engine_id

            with patch.object(DockerEngine, 'create', autospec=True, side_effect=observe):
                code, output = self.invoke('check')
            self.assertEqual(0, code, output)
            self.assertEqual([(self.image, self.image)], created)
            with self.assertRaises(ContractError):
                verify_installation(replace(self.descriptors[0], execution_image_digest=wrong[7:]),
                                    self.artifact.read_bytes(), image_root='/app/src')


@unittest.skipUnless(DOCKER and POSTGRES, 'Opt-in combined Docker and PostgreSQL acceptance')
class ImageIdentityActivationTests(DockerFixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _isolation()
        os.environ['KURAFOLIO_TEST_PORT']
        from scripts.postgres import PG_IMAGE
        _image_id(PG_IMAGE)  # Do not let the PostgreSQL harness pull an absent pin.
        activation_harness.ActivationPostgresTests.setUpClass.__func__(cls)

    provision = activation_harness.ActivationPostgresTests.provision
    initialize_identity = activation_harness.ActivationPostgresTests.initialize_identity

    def test_ac_imp_116_01_real_catalog_and_activation_clis_use_one_local_id(self):
        """AC-IMP-116-01: activate against the real catalog and readiness receipt."""
        from kurafolio.persistence.closure_migration import migrate_account_closures
        from kurafolio.persistence.validator_migration import migrate_bounded_validators
        from kurafolio.persistence.market_migration import migrate_market
        from kurafolio.persistence.scale_migration import migrate_import_scale
        from kurafolio.persistence.streams_migration import migrate_competing_streams
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.preferences_migration import migrate_preferences

        self.provision(level=3)
        self.track_launchers()
        descriptors = self.descriptors
        definitions = tuple(sorted((Definition(d.plugin_id, d.provider_id, d.plugin_id,
                                               'Synthetic content test', None) for d in descriptors),
                                   key=lambda d: d.plugin_id))
        catalog = CatalogSnapshot(1, '1', definitions, descriptors,
                                  tuple(Availability(installation_id(d), 'ACTIVE', '1') for d in descriptors))
        catalog_path = private_file(self.root / 'catalog.json', canonical(primitive(catalog)))
        proof_path = private_file(self.root / 'proofs.json', canonical({
            'format': 'source-proof-input-v1',
            'installations': [dict(installation_id=installation_id(d),
                                   artifact_file=self.artifact.name, image_root='/app/src') for d in descriptors],
        }))
        runtime, identity, worker, market = (self.roles[key] for key in ('runtime_role', 'gateway_role', 'worker_role', 'market_role'))
        common = ('--secret-file', str(self.secret_path), '--runtime-role', runtime,
                  '--identity-role', identity, '--key-file', str(self.key_path))
        with self.catalog_cleanup_checked():
            result = self.cli('sources', 'catalog-apply', *common, '--source-catalog-file', str(catalog_path),
                              '--source-proof-file', str(proof_path), '--expected-catalog-revision', '0')
        self.assertIs(result['changed'], True)
        with self.owner.engine.connect() as conn:
            rows = execute(conn, 'SELECT descriptor_bytes FROM wl_sources.installations').scalars().all()
        self.assertEqual([self.digest] * len(descriptors),
                         [json.loads(row)['execution_image_digest'] for row in rows])

        self.initialize_identity()
        for migrate in (migrate_ingestion, migrate_invite_status, migrate_preferences, migrate_account_closures,
                        migrate_bounded_validators):
            migrate(self.owner, runtime, identity, worker, self.key_digest, catalog)
        migrate_market(self.owner, runtime, identity, worker, market, self.key_digest, catalog)
        migrate_import_scale(self.owner, runtime, identity, worker, market, self.key_digest, catalog)
        migrate_competing_streams(self.owner, runtime, identity, worker, market, self.key_digest, catalog)
        from kurafolio.persistence.fx_migration import migrate_market_fx
        migrate_market_fx(self.owner, runtime, identity, worker, market, self.key_digest, catalog)
        profiles = [profile(installation_id=installation_id(d), image_digest=self.digest,
                            distribution=d.package_distribution, entry_point=d.entry_point_target,
                            format_versions=list(d.format_versions),
                            identity_policy=('provider_scoped_stable' if d.provider_id == 'bullbitcoin'
                                             else 'snapshot_semantic')) for d in descriptors]
        self.profiles.write_bytes(codec.encode(profiles))
        self.check_readiness()
        values = (self.secret_path, runtime, identity, worker, market, self.key_path, self.profiles,
                  self.instance, uuid.uuid4(), '1', self.receipt)
        args = [part for flag, value in zip(FLAGS, values, strict=True) for part in ('--'+flag, str(value))]
        self.assertIs(self.cli('operator', 'activate-ingestion', *args)['ready'], True)

    def cli(self, *args):
        result = subprocess.run([sys.executable, '-m', 'kurafolio.web_v2', *args],
                                cwd=ROOT, capture_output=True, timeout=90)
        self.assertLess(len(result.stdout) + len(result.stderr), 8192)
        if result.returncode:
            code = json.loads(result.stderr).get('error')
            self.fail(f'{args[1]} returned {code}')
        return json.loads(result.stdout)
