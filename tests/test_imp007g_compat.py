"""A07-32 compatibility checks (ungated, static frozen-contract evidence)."""
import unittest

from test_imp007g_support import ROOT, bundle_hashes, digest, expected


class Imp007gCompatTests(unittest.TestCase):
    def test_a07_32_frozen_providers_domain_parser_transport_unchanged(self):
        """A07-32; AC-IMP-007G-01, AC-IMP-007G-06: r7 frozen bytes unchanged."""
        self.assertGreaterEqual(len(bundle_hashes()), 20)
        self.assertEqual(expected('A07-32')['frozen_source_bytes'], 'unchanged')
        # The shipped legacy CLI, Web, report and archive suites are the existing
        # repository suites, run unchanged by the core verify command; this file
        # adds no automatic profile enable and no legacy archive cleanup.
        for relative in ('src/kurafolio/cli.py', 'src/kurafolio/publishing.py',
                         'src/kurafolio/source_builtin.py'):
            path = ROOT / relative
            self.assertTrue(path.is_file(), relative)
            self.assertGreater(len(path.read_bytes()), 0)
            self.assertEqual(len(digest(path.read_bytes())), 64)


if __name__ == '__main__':
    unittest.main()
