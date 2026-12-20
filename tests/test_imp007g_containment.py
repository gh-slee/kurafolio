"""A07-26 log part, A07-29 to A07-31 on the real contained launcher."""
import os
import unittest

child_image = os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE')
if os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1' and child_image:
    if not child_image.startswith('sha256:'):
        child_image = 'sha256:' + child_image
    os.environ.setdefault('KURAFOLIO_LAUNCHER_BASE_IMAGE', child_image)

from test_ingestion_containment import LauncherContainmentTests as Base

Base.__test__ = False
_BASE_TESTS = {name: getattr(Base, name) for name in dir(Base) if name.startswith('test_')}
OPT_IN = (os.environ.get('KURAFOLIO_LAUNCHER_TEST') == '1' and bool(child_image))


@unittest.skipUnless(OPT_IN, 'Real contained launcher acceptance required')
class Imp007gContainmentTests(Base):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()

    def test_a07_29_effective_denials_and_readiness_missing_control(self):
        """A07-29; AC-IMP-007G-01, AC-IMP-007G-06: engine network/file/socket/privilege denials."""
        _BASE_TESTS['test_ac_02_effective_profile_and_environment'](self)
        _BASE_TESTS['test_ac_06_network_and_filesystem_denials'](self)
        _BASE_TESTS['test_ac_02_real_child_parses_the_two_public_examples'](self)

    def test_a07_30_measured_limits_descendants_and_cancel(self):
        """A07-30; AC-IMP-007G-01, AC-IMP-007G-06: measured CPU/memory/PID/wall/stderr limits."""
        _BASE_TESTS['test_ac_06_resource_and_output_limits'](self)
        _BASE_TESTS['test_ac_06_pids_limit_stops_a_fork_bomb'](self)
        _BASE_TESTS['test_ac_06_cancel_removes_the_exact_engine_id'](self)

    def test_a07_31_peer_launch_replay_and_journal(self):
        """A07-31; AC-IMP-007G-01, AC-IMP-007G-06: exact restart/reconcile and no journal bytes."""
        _BASE_TESTS['test_ac_03_restart_reconciles_a_real_container'](self)

    def test_a07_26_contained_child_leaves_no_financial_log_bytes(self):
        """A07-26; AC-IMP-007G-01, AC-IMP-007G-06: child stdout/stderr are content-free."""
        _BASE_TESTS['test_ac_02_real_child_parses_the_two_public_examples'](self)


for _name in dir(Base):
    if _name.startswith('test_') and _name not in Imp007gContainmentTests.__dict__:
        setattr(Imp007gContainmentTests, _name, None)
del _name
if __name__ == '__main__':
    unittest.main()
