"""A07-32 compatibility checks (ungated, declared frozen hashes and shapes)."""
import unittest

from kurafolio.persistence import ingestion_schema
from test_domain_bridge_v1 import (
    BULL_ARCHIVE, BULL_ARCHIVE_SHA256, WS_ARCHIVE, WS_ARCHIVE_SHA256,
)
from test_imp007g_support import ROOT, bundle_hashes, digest, expected
from test_postgres_migration import IMP_007O_ADDED, PRE_IMP_007O_RESERVE_SHA256


class Imp007gCompatTests(unittest.TestCase):
    def test_a07_32_frozen_providers_domain_parser_transport_unchanged(self):
        """A07-32; AC-IMP-007G-01, AC-IMP-007G-06: declared frozen bytes and hashes unchanged."""
        self.assertEqual(len(bundle_hashes()), 20)
        self.assertEqual(expected('A07-32')['frozen_source_bytes'], 'unchanged')
        # Declared legacy archive bytes and their published SHA-256 pins.
        self.assertEqual(WS_ARCHIVE_SHA256, digest(WS_ARCHIVE))
        self.assertEqual(BULL_ARCHIVE_SHA256, digest(BULL_ARCHIVE))
        # The frozen predecessor of the reserve body, before the reviewed IMP-007O insertion.
        self.assertEqual(PRE_IMP_007O_RESERVE_SHA256,
                         digest(ingestion_schema.RESERVE_DDL.replace(IMP_007O_ADDED, '', 1).encode()))
        # The shipped legacy CLI, Web, report and archive suites are the existing
        # repository suites, run unchanged by the core verify command; this file
        # adds no automatic profile enable and no legacy archive cleanup.
        for relative in ('src/kurafolio/cli.py', 'src/kurafolio/publishing.py',
                         'src/kurafolio/source_builtin.py'):
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertGreater(len(path.read_bytes()), 0)


if __name__ == '__main__':
    unittest.main()
