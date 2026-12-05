"""HTTP and worker transport self-tests for AC-IMP-007U."""
from dataclasses import replace
import contextlib
import io
from pathlib import Path
import tempfile
import unittest

from test_ingestion_worker import INSTANCE, make_peers

from kurafolio.web_v2.__main__ import main
from kurafolio.web_v2.config import HandoffSettings


class HandoffConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.ca, cls.cert, cls.key, _ = make_peers(directory.name, ('api',))['api']

    def test_ac_01_upload_configuration(self):
        """AC-IMP-007U-01: configured upload uses a verified worker peer."""
        settings = HandoffSettings('https://127.0.0.1:32801', 'worker.ingestion.test',
                                   INSTANCE, self.ca, self.cert, self.key)
        self.assertEqual((settings.host, settings.port), ('127.0.0.1', 32801))
        self.assertEqual(settings.peer_tls().peer_role, 'worker')
        self.assertNotIn(str(self.key), repr(settings))
        for field, values in {
            'url': ('http://example.test:12', 'https://example.test', 'https://example.test:0',
                    'https://example.test:65536', 'https://example.test:12/',
                    'https://example.test:12?', 'https://example.test:12#',
                    'https://@example.test:12', 'https://example.test:12\n'),
            'peer_dns': ('*', 'a\n', ''),
            'instance_id': ('not-a-uuid', '00000000-0000-0000-0000-000000000000'),
            'key_file': (str(self.key), Path(self.key.parent / 'missing.key')),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, '^Invalid explicit identity configuration$'):
                        replace(settings, **{field: value})

    def test_ac_01_serve_rejects_partial_or_wrong_profile(self):
        """AC-IMP-007U-01: handoff flags are all-or-none and ingestion-only."""
        base = ['serve', '--identity-file', 'unused', '--financial-file', 'unused',
                '--key-file', 'unused', '--origin', 'http://localhost', '--host',
                '127.0.0.1', '--port', '32801']
        flags = ['--handoff-url', 'https://127.0.0.1:32802', '--handoff-peer-dns',
                 'worker.ingestion.test', '--handoff-instance-id', INSTANCE,
                 '--handoff-ca-file', str(self.ca), '--handoff-cert-file', str(self.cert),
                 '--handoff-key-file', str(self.key)]
        for profile, args in [('ingestion', flags[:2]), ('identity', flags), ('sources', flags)]:
            with self.subTest(profile=profile), contextlib.redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as exited:
                    main(base + ['--schema-profile', profile] + args)
                self.assertEqual(exited.exception.code, 2)
                self.assertIn('All six --handoff flags', stderr.getvalue())
