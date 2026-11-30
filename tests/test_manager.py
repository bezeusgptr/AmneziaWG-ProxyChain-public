"""Public fixtures only; no real key generation or network operations."""
import sys
import tempfile
import unittest
from pathlib import Path
from contextlib import contextmanager
from vpnchain.db import SCHEMA
import sqlite3

@contextmanager
def connect(path):
    c = sqlite3.connect(path)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()

def init_db(path):
    with connect(path) as c:
        c.executescript(SCHEMA)
from vpnchain.active import Manager, Rejected

K1 = 'AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE='
K2 = 'AgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgI='
K3 = 'AwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwM='
OWNER = '10.8.0.10/32'
TEST = '10.8.0.11/32'

class Runtime:
    def __init__(self):
        self.peers = {K1: OWNER, K2: TEST}
        self.calls = []
        self.fail = False
    def snapshot(self):
        return ('PUBLIC-INTERFACE-SIGNATURE', self.peers.copy())
    def set_peer(self, key, address):
        self.calls.append((key, address))
        if self.fail:
            self.fail = False
            raise RuntimeError('PUBLIC-ERROR-MUST-NOT-ESCAPE')
        if address is None:
            self.peers.pop(key, None)
        else:
            self.peers[key] = address

class ManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = self.root / 'peers.sqlite'
        init_db(self.db)
        self.db.chmod(0o600)
        with connect(self.db) as c:
            c.executemany('INSERT INTO peers(name,public_key,address) VALUES(?,?,?)',
                          [('owner', K1, OWNER), ('proof', K2, TEST)])
        self.conf = self.root / 'awg0.conf'
        self.before = ('[Interface]\nPrivateKey = PUBLIC-FIXTURE-NOT-A-KEY\nAddress = 10.8.0.1/24\nJc = 4\n\n'
                       f'[Peer]\nPublicKey = {K1}\nAllowedIPs = {OWNER}\n\n'
                       f'[Peer]\nPublicKey = {K2}\nAllowedIPs = {TEST}\n').encode()
        self.conf.write_bytes(self.before)
        self.conf.chmod(0o600)
        self.state = self.root / 'state'
        self.state.mkdir(mode=0o700)
        self.rt = Runtime()
    def tearDown(self):
        self.tmp.cleanup()
    def manager(self, **kw):
        self.assertIsNotNone(Manager, 'active manager is not implemented')
        return Manager(self.db, self.conf, self.state, self.rt,
                       protected_peers=[{'name': 'owner', 'public_key': K1, 'address': OWNER}], **kw)
    def row(self, name='proof'):
        with connect(self.db) as c:
            r = c.execute('SELECT * FROM peers WHERE name=?', (name,)).fetchone()
            return dict(r) if r else None
    def test_disable_preserves_owner_interface_and_inode(self):
        ino = self.conf.stat().st_ino
        m = self.manager()
        m.mutate('disable', 'proof')
        self.assertEqual(self.row()['enabled'], 0)
        self.assertEqual(self.rt.peers, {K1: OWNER})
        self.assertIn(f'PublicKey = {K1}\nAllowedIPs = {OWNER}', self.conf.read_text())
        self.assertNotIn(K2, self.conf.read_text())
        self.assertTrue(self.conf.read_bytes().startswith(self.before.split(b'[Peer]')[0]))
        self.assertEqual(self.conf.stat().st_ino, ino)
        self.assertFalse((self.state / 'pending.json').exists())

    def test_reenable_restores_only_target(self):
        m = self.manager()
        m.mutate('disable', 'proof')
        m.mutate('enable', 'proof')
        self.assertEqual(self.row()['enabled'], 1)
        self.assertEqual(self.rt.peers, {K1: OWNER, K2: TEST})
        self.assertIn(K2, self.conf.read_text())

    def test_remove_only_target(self):
        self.manager().mutate('remove', 'proof')
        self.assertIsNone(self.row())
        self.assertEqual(self.rt.peers, {K1: OWNER})
        self.assertNotIn(K2, self.conf.read_text())

    def test_add_one_time_config_three_layers(self):
        m = self.manager(issue=lambda: ('PUBLIC-PRIVATE-FIXTURE', K3))
        result = m.mutate('add', 'new', {'address': '10.8.0.12/32'})
        self.assertEqual(self.row('new')['public_key'], K3)
        self.assertEqual(self.rt.peers[K3], '10.8.0.12/32')
        self.assertIn(K3, self.conf.read_text())
        self.assertIn('PUBLIC-PRIVATE-FIXTURE', result.client_config)
        self.assertNotIn('PUBLIC-PRIVATE-FIXTURE', self.conf.read_text())
        with connect(self.db) as c:
            self.assertNotIn('PUBLIC-PRIVATE-FIXTURE', str(list(c.execute('SELECT * FROM peers'))))

    def test_rotate_replaces_only_target_and_one_time_config(self):
        result = self.manager(issue=lambda: ('PUBLIC-PRIVATE-FIXTURE', K3)).mutate('rotate', 'proof')
        self.assertEqual(self.row()['public_key'], K3)
        self.assertEqual(self.rt.peers, {K1: OWNER, K3: TEST})
        self.assertNotIn(K2, self.conf.read_text())
        self.assertIn('PUBLIC-PRIVATE-FIXTURE', result.client_config)

    def test_failed_live_apply_rolls_back_all_layers_and_sanitizes(self):
        self.rt.fail = True
        with self.assertRaisesRegex(Rejected, '^APPLY_ROLLED_BACK$'):
            self.manager().mutate('disable', 'proof')
        self.assertEqual(self.conf.read_bytes(), self.before)
        self.assertEqual(self.row()['enabled'], 1)
        self.assertEqual(self.rt.peers, {K1: OWNER, K2: TEST})

    def test_write_failure_rolls_back_and_preserves_inode(self):
        from unittest.mock import patch
        from vpnchain import active
        original = active.replace_fd
        count = [0]
        def fail_once(fd, data):
            count[0] += 1
            if count[0] == 1:
                raise OSError('PUBLIC-PRIVATE-FIXTURE')
            return original(fd, data)
        with patch('vpnchain.active.replace_fd', fail_once):
            with self.assertRaises(Rejected):
                self.manager().mutate('disable', 'proof')
        self.assertEqual(self.conf.read_bytes(), self.before)
        self.assertEqual(self.row()['enabled'], 1)
        self.assertEqual(self.rt.peers, {K1: OWNER, K2: TEST})

    def test_crash_journal_recovers_without_touching_owner(self):
        from unittest.mock import patch
        from vpnchain import active
        original = active.replace_fd
        def crash(fd, data):
            original(fd, data)
            raise SystemExit('PUBLIC-SIMULATED-CRASH')
        with patch('vpnchain.active.replace_fd', crash):
            with self.assertRaises(SystemExit):
                self.manager().mutate('disable', 'proof')
        self.assertTrue((self.state / 'pending.json').exists())
        self.manager().recover()
        self.assertEqual(self.conf.read_bytes(), self.before)
        self.assertEqual(self.rt.peers, {K1: OWNER, K2: TEST})
        self.assertEqual(self.row()['enabled'], 1)
        self.assertFalse((self.state / 'pending.json').exists())

    def test_readback_mismatch_is_not_committed(self):
        original = self.rt.set_peer
        def ignore_target(key, address):
            if address is not None:
                original(key, address)
        self.rt.set_peer = ignore_target
        with self.assertRaises(Rejected):
            self.manager().mutate('disable', 'proof')
        self.assertEqual(self.row()['enabled'], 1)
        self.assertEqual(self.conf.read_bytes(), self.before)

    def test_invalid_input_rejected_before_issuance(self):
        issued = []
        m = self.manager(issue=lambda: issued.append(True) or ('PUBLIC-PRIVATE-FIXTURE', K3))
        cases = [('add', '../bad', {}), ('add', '-x', {}), ('add', 'new', {'address': '0.0.0.0/0'}),
                 ('add', 'new', {'address': OWNER}), ('add', 'new', {'address': '10.8.0.254/32'}),
                 ('add', 'new', {'address': '10.8.0.12/32\nPostUp = shell'}),
                 ('add', 'new', {'platform': '<script>'}), ('add', 'new', {'server_endpoint': 'evil:9'}),
                 ('add', 'new', {'export_profile': 'invalid'}), ('add', 'new', {'unknown': 'value'})]
        for action, name, form in cases:
            with self.subTest(name=name, form=form):
                with self.assertRaises(Rejected):
                    m.mutate(action, name, form)
        self.assertEqual(issued, [])
        self.assertEqual(self.rt.calls, [])
        self.assertEqual(self.conf.read_bytes(), self.before)

    def test_protected_owner_all_mutations_rejected(self):
        for action in ('enable', 'disable', 'remove', 'rotate'):
            with self.subTest(action=action):
                with self.assertRaisesRegex(Rejected, 'PROTECTED_PEER'):
                    self.manager().mutate(action, 'owner')
        self.assertEqual(self.rt.calls, [])

    def test_drift_blocks_before_writes(self):
        self.rt.peers[K3] = '10.8.0.99/32'
        with self.assertRaisesRegex(Rejected, 'DRIFT'):
            self.manager().mutate('disable', 'proof')
        self.assertEqual(self.rt.calls, [])
        self.assertEqual(self.conf.read_bytes(), self.before)

    def test_lock_and_symlink_fail_closed(self):
        m = self.manager()
        with m.locked():
            with self.assertRaisesRegex(Rejected, 'BUSY'):
                m.mutate('disable', 'proof')
        moved = self.conf.with_suffix('.saved')
        self.conf.rename(moved)
        self.conf.symlink_to(moved)
        with self.assertRaises(Rejected):
            m.mutate('disable', 'proof')
        self.assertEqual(moved.read_bytes(), self.before)
        self.assertEqual(self.rt.calls, [])

    def test_partial_write_crash_recovery(self):
        from unittest.mock import patch
        import os
        def crash(fd, data):
            os.lseek(fd,0,0); os.write(fd,data[:len(data)-10]); os.fsync(fd)
            raise SystemExit('PUBLIC-PARTIAL-CRASH')
        with patch('vpnchain.active.replace_fd', crash):
            with self.assertRaises(SystemExit): self.manager(issue=lambda: ('PUBLIC-PRIVATE-FIXTURE',K3)).mutate('rotate','proof')
        self.manager().recover()
        self.assertEqual(self.conf.read_bytes(),self.before)
        self.assertEqual(self.rt.peers,{K1:OWNER,K2:TEST})

    def test_uncertain_commit_keeps_known_after_journal_for_recovery(self):
        from unittest.mock import patch
        from vpnchain import active
        connect_original = active.sqlite3.connect
        class Connection:
            def __init__(self,*a,**kw): self.c=connect_original(*a,**kw)
            @property
            def row_factory(self): return self.c.row_factory
            @row_factory.setter
            def row_factory(self,v): self.c.row_factory=v
            def __getattr__(self,n): return getattr(self.c,n)
            def commit(self):
                self.c.commit()
                raise OSError('PUBLIC-LOST-COMMIT-RESPONSE')
        with patch('vpnchain.active.sqlite3.connect',Connection):
            with self.assertRaisesRegex(Rejected,'COMMIT_STATE_UNCERTAIN'):
                self.manager().mutate('disable','proof')
        self.assertTrue((self.state/'pending.json').exists())
        self.manager().recover()
        self.assertEqual(self.row()['enabled'],0)
        self.assertNotIn(K2,self.rt.peers)
        self.assertFalse((self.state/'pending.json').exists())

    def test_configured_nondefault_protected_identity_is_never_mutated(self):
        # A deployment may protect a managed-range peer as well as a reserved peer.
        m = self.manager()
        m.protected_peers.append(dict(name='proof', public_key=K2, address=TEST))
        for action in ('enable', 'disable', 'remove', 'rotate'):
            with self.subTest(action=action), self.assertRaisesRegex(Rejected, '^PROTECTED_PEER$'):
                m.mutate(action, 'proof')
        self.assertEqual(self.rt.calls, [])
        self.assertEqual(self.conf.read_bytes(), self.before)

    def test_changed_protected_identity_stops_before_issuance(self):
        issued = []
        m = self.manager(issue=lambda: issued.append(True) or ('PUBLIC-PRIVATE-FIXTURE', K3))
        m.protected_peers[0]['public_key'] = K3
        with self.assertRaisesRegex(Rejected, '^PROTECTED_IDENTITY_CHANGED$'):
            m.mutate('add', 'new')
        self.assertEqual(issued, [])
        self.assertEqual(self.rt.calls, [])
        self.assertEqual(self.conf.read_bytes(), self.before)

if __name__ == '__main__':
    unittest.main()
