"""F1 regressions: real PUBLIC files/SQLite; external writers ignore our lock."""
import unittest
import test_manager as fixtures
from test_manager import K1, K2, OWNER, TEST
from vpnchain.active import Rejected


class ConfigDriftTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ManagerTests('test_disable_preserves_owner_interface_and_inode')
        self.f.setUp()

    def tearDown(self):
        self.f.tearDown()

    def inject(self, kind):
        f = self.f
        changed = f.before.replace(b'Jc = 4', b'Jc = 5')
        if kind == 'bytes':
            f.conf.write_bytes(changed)
        else:
            # Retain the old mounted inode for exact no-write verification.
            f.conf.rename(f.root / 'original.conf')
            f.conf.write_bytes(f.before)
            f.conf.chmod(0o600)
        return f.conf.read_bytes()

    def assert_stopped(self, expected, calls):
        f = self.f
        self.assertEqual(f.conf.read_bytes(), expected)
        old = f.root / 'original.conf'
        if old.exists():
            self.assertEqual(old.read_bytes(), f.before)
        self.assertEqual(f.row()['enabled'], 1)
        self.assertEqual(len(f.rt.calls), calls)
        self.assertEqual(f.rt.peers[K1], OWNER)
        self.assertTrue((f.state / 'pending.json').exists())
        # Recovery must not overwrite unknown state or make further native calls.
        with self.assertRaises(Rejected):
            f.manager().recover()
        self.assertEqual(f.conf.read_bytes(), expected)
        self.assertEqual(len(f.rt.calls), calls)
        self.assertTrue((f.state / 'pending.json').exists())

    def test_foreign_bytes_before_live_preserved_with_zero_native_calls(self):
        f = self.f
        m = f.manager()
        journal = m.journal
        observed = []
        def drift(record):
            journal(record)
            observed.append(self.inject('bytes'))
        m.journal = drift
        with self.assertRaises(Rejected):
            m.mutate('disable', 'proof')
        self.assert_stopped(observed[0], 0)
        self.assertEqual(f.rt.peers, {K1: OWNER, K2: TEST})

    def test_foreign_bytes_after_live_preserved_without_commit_or_rollback_write(self):
        f = self.f
        original = f.rt.set_peer
        observed = []
        def drift(key, address):
            original(key, address)
            observed.append(self.inject('bytes'))
        f.rt.set_peer = drift
        with self.assertRaises(Rejected):
            f.manager().mutate('disable', 'proof')
        self.assert_stopped(observed[0], 1)
        self.assertEqual(f.rt.peers, {K1: OWNER})

    def test_inode_replacement_before_live_preserves_both_files(self):
        f = self.f
        m = f.manager()
        journal = m.journal
        observed = []
        def drift(record):
            journal(record)
            observed.append(self.inject('inode'))
        m.journal = drift
        with self.assertRaises(Rejected):
            m.mutate('disable', 'proof')
        self.assert_stopped(observed[0], 0)

    def test_inode_replacement_after_live_preserves_both_files(self):
        f = self.f
        original = f.rt.set_peer
        observed = []
        def drift(key, address):
            original(key, address)
            observed.append(self.inject('inode'))
        f.rt.set_peer = drift
        with self.assertRaises(Rejected):
            f.manager().mutate('disable', 'proof')
        self.assert_stopped(observed[0], 1)

    def test_inode_replacement_during_initial_snapshot_stops_before_live(self):
        f = self.f
        original = f.rt.snapshot
        changed = []
        def drift():
            if not changed:
                changed.append(self.inject('inode'))
            return original()
        f.rt.snapshot = drift
        with self.assertRaises(Rejected):
            f.manager().mutate('disable', 'proof')
        self.assert_stopped(changed[0], 0)


if __name__ == '__main__':
    unittest.main()
