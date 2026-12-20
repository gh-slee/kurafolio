"""A07-26 log part, A07-29 to A07-31 on the real contained launcher."""
import os
import unittest

OPT_IN = (os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1'
          and bool(os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE')))


@unittest.skipUnless(OPT_IN, 'Real contained launcher acceptance required')
class Imp007gContainmentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_ingestion_containment import LauncherContainmentTests
        child = os.environ['KURAFOLIO_LAUNCHER_CHILD_IMAGE']
        if not child.startswith('sha256:'):
            child = 'sha256:' + child
        os.environ.setdefault('KURAFOLIO_LAUNCHER_BASE_IMAGE', child)
        cls.base_type = LauncherContainmentTests
        cls.base_type.setUpClass.__func__(cls)

    @classmethod
    def doClassCleanups(cls):
        return super().doClassCleanups()

    def _call(self, name):
        return getattr(self.base_type, name)(self)

    def test_a07_29_effective_denials_and_readiness_missing_control(self):
        """A07-29; AC-IMP-007G-01, AC-IMP-007G-06: engine network/file/socket/privilege denials."""
        self._call('test_ac_02_effective_profile_and_environment')
        self._call('test_ac_06_network_and_filesystem_denials')

    def test_a07_30_measured_limits_descendants_and_cancel(self):
        """A07-30; AC-IMP-007G-01, AC-IMP-007G-06: measured CPU/memory/PID/wall/stderr limits."""
        self._call('test_ac_06_resource_and_output_limits')
        self._call('test_ac_06_pids_limit_stops_a_fork_bomb')
        self._call('test_ac_06_cancel_removes_the_exact_engine_id')

    def test_a07_31_peer_launch_replay_and_journal(self):
        """A07-31; AC-IMP-007G-01, AC-IMP-007G-06: exact restart/reconcile and no journal bytes."""
        self._call('test_ac_03_restart_reconciles_a_real_container')

    def test_a07_26_contained_child_leaves_no_financial_log_bytes(self):
        """A07-26; AC-IMP-007G-01, AC-IMP-007G-06: child stdout/stderr are content-free."""
        self._call('test_ac_02_effective_profile_and_environment')


if __name__ == '__main__':
    unittest.main()
