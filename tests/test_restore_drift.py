"""F1-R: real PUBLIC files/SQLite, no live credentials or network."""
import unittest
from unittest.mock import patch
import test_manager as fixtures
from vpnchain import active


class RestoreDriftTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ManagerTests('test_disable_preserves_owner_interface_and_inode')
        self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def prepare(self, recovery):
        f = self.f
        if recovery:
            def crash(fd, data):
                raise SystemExit('PUBLIC-CRASH')
            with patch('vpnchain.active.replace_fd', crash):
                with self.assertRaises(SystemExit):
                    f.manager().mutate('disable', 'proof')
        else:
            f.rt.fail = True

    def inject(self, replacement):
        f = self.f
        if replacement:
            f.conf.rename(f.root / 'original.conf')
        foreign = f.before.replace(b'Jc = 4', b'Jc = 5')
        f.conf.write_bytes(foreign)
        f.conf.chmod(0o600)
        return foreign

    def assert_stopped(self, foreign):
        f = self.f
        self.assertEqual(f.conf.read_bytes(), foreign, 'foreign config overwritten')
        old = f.root / 'original.conf'
        if old.exists():
            self.assertEqual(old.read_bytes(), f.before, 'detached inode written')
        self.assertEqual(f.row()['enabled'], 1)
        self.assertEqual(f.rt.peers[fixtures.K1], fixtures.OWNER)
        self.assertTrue((f.state / 'pending.json').exists(), 'intent lost')
        calls = list(f.rt.calls)
        with self.assertRaises(active.Rejected):
            f.manager().recover()
        self.assertEqual(f.rt.calls, calls, 'unknown drift must stop before native retry')
        self.assertEqual(f.conf.read_bytes(), foreign)
        self.assertTrue((f.state / 'pending.json').exists())

    def exercise(self, recovery, replacement):
        f = self.f
        self.prepare(recovery)
        native = f.rt.set_peer
        observed = []
        def drift(key, address):
            native(key, address)
            if key == fixtures.K2 and address == fixtures.TEST:
                observed.append(self.inject(replacement))
        f.rt.set_peer = drift
        with self.assertRaisesRegex(active.Rejected,
                                    '^CONFIG_(DRIFT|REPLACED)$' if recovery else
                                    '^ROLLBACK_REQUIRES_RECOVERY$'):
            if recovery:
                f.manager().recover()
            else:
                f.manager().mutate('disable', 'proof')
        self.assertEqual(len(observed), 1)
        self.assert_stopped(observed[0])

    def test_rollback_same_inode_drift_preserves_bytes_and_intent(self):
        self.exercise(False, False)

    def test_recovery_same_inode_drift_preserves_bytes_and_intent(self):
        self.exercise(True, False)

    def test_rollback_path_replacement_preserves_both_inodes_and_intent(self):
        self.exercise(False, True)

    def test_recovery_path_replacement_preserves_both_inodes_and_intent(self):
        self.exercise(True, True)

    def test_recovery_snapshot_drift_stops_before_first_native_restore(self):
        f = self.f
        self.prepare(True)
        calls = list(f.rt.calls)
        snapshot = f.rt.snapshot
        observed = []
        def drift():
            if not observed:
                observed.append(self.inject(False))
            return snapshot()
        f.rt.snapshot = drift
        with self.assertRaises(active.Rejected):
            f.manager().recover()
        self.assertEqual(f.rt.calls, calls)
        self.assert_stopped(observed[0])

    def test_final_restore_readback_checks_named_identity(self):
        f = self.f
        self.prepare(True)
        snapshot = f.rt.snapshot
        observed = []
        def drift():
            # Restore's final native readback occurs once the target is restored.
            if f.rt.peers.get(fixtures.K2) == fixtures.TEST and not observed:
                observed.append(self.inject(True))
            return snapshot()
        f.rt.snapshot = drift
        with self.assertRaisesRegex(active.Rejected, '^CONFIG_REPLACED$'):
            f.manager().recover()
        self.assert_stopped(observed[0])


if __name__ == '__main__':
    unittest.main()
