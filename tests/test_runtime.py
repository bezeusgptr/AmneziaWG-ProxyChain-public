import base64
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from vpnchain.active import Rejected
from vpnchain.native import Native

PUB = base64.b64encode(bytes(range(32))).decode()
PRIVATE = base64.b64encode(bytes(range(32,64))).decode()
IDENTITY = 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa 1234 2000-01-01T22:16:03.000000000Z true'
class NativeTests(unittest.TestCase):
    def native(self):
        self.assertIsNotNone(Native, 'native bridge not implemented')
        self.calls = []
        def run(cmd, **kw):
            self.calls.append((cmd, kw))
            class R:
                returncode = 0
                stderr = 'PUBLIC-DIAGNOSTIC-MUST-NOT-ESCAPE'
                stdout = ''
            r = R()
            if cmd[1] == 'inspect': r.stdout = IDENTITY
            elif cmd[-1] == 'genkey': r.stdout = PRIVATE + '\n'
            elif cmd[-1] == 'pubkey': r.stdout = PUB + '\n'
            elif 'showconf' in cmd: r.stdout = f'[Interface]\nPrivateKey = PUBLIC-FIXTURE\nListenPort = 51820\n\n[Peer]\nPublicKey = {PUB}\nAllowedIPs = 10.8.0.11/32\nEndpoint = 198.51.100.8:2345\n'
            return r
        return Native(container_id='a' * 64, run=run)
    def test_snapshot_and_addressed_apply_use_fixed_argv(self):
        n = self.native()
        snapshot = n.snapshot()
        self.assertEqual(snapshot[1], {PUB: '10.8.0.11/32'})
        n.set_peer(PUB, '10.8.0.11/32')
        n.set_peer(PUB, None)
        self.assertEqual(self.calls[-1][0], ['/usr/bin/docker','exec','a' * 64,'awg','set','awg0','peer',PUB,'remove'])
        for cmd, kw in self.calls:
            self.assertFalse(kw.get('shell', False))
            self.assertEqual(kw['timeout'], 5)
            self.assertNotIn(PRIVATE, ' '.join(cmd))
    def test_issuance_only_private_pipe_and_fixture_seed_denial(self):
        n = self.native()
        self.assertEqual(n.issue(), (PRIVATE, PUB))
        self.assertEqual(self.calls[-1][1]['input'], PRIVATE + '\n')
        with patch.dict(os.environ, {'VPNCHAIN_TEST_SEED':'PUBLIC'}):
            with self.assertRaises(Rejected): n.issue()

    def test_same_container_after_boot_is_allowed_other_container_denied(self):
        n = self.native()
        call = n.call
        def changed(args, data=None):
            if args[0] == 'inspect': return IDENTITY.replace(' 1234 ', ' 2345 ').replace('22:16:03','23:16:03')
            return call(args, data)
        n.call = changed
        n.guard()
        n.call = lambda args,data=None: IDENTITY.replace(IDENTITY[:64], '0'*64)
        with self.assertRaises(Rejected): n.guard()

    def test_native_failures_suppress_subprocess_and_exception_material(self):
        import contextlib
        import io
        from types import SimpleNamespace
        for result in (SimpleNamespace(returncode=1, stdout=PRIVATE, stderr=PRIVATE),
                       SimpleNamespace(returncode=0, stdout='x' * 1048577, stderr=PRIVATE),
                       TimeoutError(PRIVATE)):
            def run(*args, **kwargs):
                if isinstance(result, Exception):
                    raise result
                return result
            n = Native(container_id='a' * 64, run=run)
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                with self.assertRaisesRegex(Rejected, '^NATIVE_FAILED$') as caught:
                    n.snapshot()
            self.assertNotIn(PRIVATE, str(caught.exception))
            self.assertEqual(out.getvalue(), '')

    def test_container_id_must_be_full_hex_before_any_command(self):
        for value in ('', 'short', '--option', 'A' * 64, None):
            with self.subTest(value=value), self.assertRaises(Rejected):
                Native(container_id=value, run=lambda *a, **kw: self.fail('native call on invalid identity'))

if __name__ == '__main__': unittest.main()
