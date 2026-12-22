"""A07-32 compatibility checks (ungated, declared frozen source pins and shapes)."""
import unittest

from kurafolio.persistence import ingestion_schema
from test_domain_bridge_v1 import (
    BULL_ARCHIVE, BULL_ARCHIVE_SHA256, WS_ARCHIVE, WS_ARCHIVE_SHA256,
)
from test_imp007g_support import ROOT, bundle_hashes, digest
from test_postgres_migration import IMP_007O_ADDED, PRE_IMP_007O_RESERVE_SHA256

# Declared frozen source pins (reviewed legacy bytes, captured from the branch base).
# Pin provenance: these files last changed in 0c88800 (2026-11-11), before the
# ingestion branch; the literal SHA-256 map records their reviewed content.
FROZEN_SOURCE_SHA256 = {
    'src/kurafolio/persistence/migrations/versions/0001_foundation.py':
        '96ab10e7de6fdce092dc891b99b6af5a62739b288985dbf26c08f2d9fc1633fb',
    'src/kurafolio/persistence/migrations/versions/0002_identity.py':
        '569d76b2512984f47590bf17404851bcdabb5ccd237e00864df642bc3c53cc6c',
    'src/kurafolio/persistence/migrations/versions/0003_source_lifecycle.py':
        '2b5c4dacc358375932783930a9a96fda55c142bad7a29e032670f85978f90452',
    'src/kurafolio/domain/canonical_v1.py':
        '8d0f90d366cff22baaf0916c58decfafcda2a47e8adc78f72b3432cb9a1ae6a4',
    'src/kurafolio/domain/validation_v1.py':
        '9b2a19159919f6668189798f00eec03244a510ce3da01086dedde10b83540050',
    'src/kurafolio/domain/legacy_bridge_v1.py':
        '4959be875aaac4787783463e16a0e907af3ba1f1923793c749147a32fb999fae',
    'src/kurafolio/data_sources/transport_v1.py':
        '55c45a6eb7d4ca9a1bece0aa05db7444996b0f6b572c4151bf3a8301d072f9cc',
    'src/kurafolio/source_builtin.py':
        '2c0e7143c5b2258f3eb1b90fc63bf455336166e57c72a3345fec1cdc905d576b',
    'src/kurafolio/source_v2.py':
        '769abca3393d5125fced7f376af8a77a4ecc7fb6c805b4fcb58ab367f8417587',
    'src/kurafolio/source_protocol.py':
        'b28a5add3e284d86a51833f6e09b3e946518adc3e26ee50c5830449cdfe90306',
}


class Imp007gCompatTests(unittest.TestCase):
    def test_a07_32_frozen_providers_domain_parser_transport_unchanged(self):
        """A07-32; AC-IMP-007G-01, AC-IMP-007G-06: declared frozen bytes and hashes unchanged."""
        self.assertEqual(len(bundle_hashes()), 20)
        # Frozen source bytes: migration providers 0001-0003, domain v1 modules,
        # parser source modules and transport_v1 against declared literal pins.
        actual = {relative: digest((ROOT / relative).read_bytes())
                  for relative in FROZEN_SOURCE_SHA256}
        self.assertEqual(FROZEN_SOURCE_SHA256, actual)
        # Declared legacy archive bytes and their published SHA-256 pins.
        self.assertEqual(WS_ARCHIVE_SHA256, digest(WS_ARCHIVE))
        self.assertEqual(BULL_ARCHIVE_SHA256, digest(BULL_ARCHIVE))
        # The frozen predecessor of the reserve body, before the reviewed IMP-007O insertion.
        self.assertEqual(PRE_IMP_007O_RESERVE_SHA256,
                         digest(ingestion_schema.RESERVE_DDL.replace(IMP_007O_ADDED, '', 1).encode()))
        # The new ingestion profile is not enabled by default (Settings defaults identity).
        from dataclasses import fields
        from kurafolio.web_v2.config import Settings
        defaults = {field.name: field.default for field in fields(Settings)}
        self.assertEqual('identity', defaults['schema_profile'])
        self.assertIsNone(defaults['source_catalog'])
        # The shipped legacy CLI, Web, report and archive suites are the existing
        # repository suites run unchanged by the core verify command; this branch
        # adds no automatic profile enable and no legacy archive cleanup.


if __name__ == '__main__':
    unittest.main()
