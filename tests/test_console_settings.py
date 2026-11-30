"""Synthetic startup settings, identity and actual public entrypoint tests."""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_manager as fixtures
from vpnchain import console
from vpnchain.active import Rejected
from vpnchain.console_settings import Settings


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.ManagerTests('test_disable_preserves_owner_interface_and_inode')
        self.f.setUp()
        self.path = self.f.root / 'settings.json'
        self.data = dict(origin='https://console.example.invalid:18443', proxy_user='operator',
                         db=str(self.f.db), config=str(self.f.conf), state=str(self.f.state),
                         container_id='a' * 64, server_public_key=fixtures.K3,
                         server_endpoint='192.0.2.10:51820',
                         protected_peers=[dict(name='owner', public_key=fixtures.K1, address=fixtures.OWNER)])
        self.save()

    def save(self):
        self.path.write_text(json.dumps(self.data))
        self.path.chmod(0o600)

    def tearDown(self):
        self.f.tearDown()

    def load(self):
        self.assertIsNotNone(Settings, 'mandatory deployment settings are not implemented')
        return Settings.load(self.path)

    def test_explicit_synthetic_settings_load_and_no_environment_fallback(self):
        with patch.dict(os.environ, {'VPNCHAIN_SERVER_ENDPOINT': 'evil.invalid:9'}):
            settings = self.load()
        self.assertEqual(settings.server_endpoint, '192.0.2.10:51820')
        self.assertEqual(settings.config, self.f.conf)
        self.assertEqual(settings.protected_peers, self.data['protected_peers'])

    def test_missing_unknown_duplicate_and_malformed_settings_fail_closed(self):
        raw = self.path.read_text()
        for bad in ('{}', '[]', '{', raw[:-1] + ',"origin":"https://evil.invalid"}'):
            with self.subTest(kind=bad[:2]):
                self.path.write_text(bad)
                with self.assertRaises(Rejected):
                    self.load()
        for key in self.data:
            changed = self.data.copy()
            del changed[key]
            self.path.write_text(json.dumps(changed))
            with self.subTest(missing=key), self.assertRaises(Rejected):
                self.load()
        self.data['extra'] = 'not-supported'
        self.save()
        with self.assertRaises(Rejected):
            self.load()

    def test_invalid_identity_origin_endpoint_and_protection_fail_closed(self):
        cases = {
            'origin': ['', 'http://console.example.invalid', 'https://u:p@example.invalid',
                       'https://example.invalid/path', 'https://example.invalid?x=1',
                       'https://example.invalid#fragment', 'https://example.invalid:0',
                       'https://example.invalid\n', 'https://-bad.invalid', None],
            'proxy_user': ['', 'operator\nX-Header: bad', 'user:name', None],
            'container_id': ['', 'abc', 'a' * 63, 'A' * 64, '--option', None],
            'server_public_key': ['', 'invalid', None],
            'server_endpoint': ['', 'example.invalid', 'example.invalid:0', 'example.invalid:65536',
                                'u:p@example.invalid:9', 'example.invalid:9/path', '192.0.2.10:9\n', None],
            'protected_peers': [[], {}, None, [dict(name='owner')],
                                [dict(name='owner', public_key=fixtures.K1, address='0.0.0.0/0')],
                                [dict(name='../owner', public_key=fixtures.K1, address=fixtures.OWNER)],
                                self.data['protected_peers'] * 2],
        }
        original = self.data.copy()
        for key, values in cases.items():
            for value in values:
                self.data = {**original, key: value}
                self.save()
                with self.subTest(field=key, value=value), self.assertRaises(Rejected):
                    self.load()

    def test_paths_modes_symlinks_and_aliases_fail_closed(self):
        original = self.data.copy()
        for key in ('db', 'config', 'state'):
            for value in ('relative', str(self.f.root / '..' / self.f.root.name / 'awg0.conf'),
                          str(self.f.root / 'absent'), None):
                self.data = {**original, key: value}
                self.save()
                with self.subTest(field=key, value=value), self.assertRaises(Rejected):
                    self.load()
        self.data = original
        self.save()
        self.path.chmod(0o644)
        with self.assertRaises(Rejected):
            self.load()
        self.path.chmod(0o600)
        for path in (self.f.db, self.f.conf, self.f.state):
            mode = path.stat().st_mode & 0o777
            path.chmod(0o777)
            with self.subTest(path=path.name), self.assertRaises(Rejected):
                self.load()
            path.chmod(mode)
        real = self.f.conf.with_suffix('.real')
        self.f.conf.rename(real)
        self.f.conf.symlink_to(real)
        with self.assertRaises(Rejected):
            self.load()
        self.f.conf.unlink()
        real.rename(self.f.conf)
        self.data['config'] = self.data['db']
        self.save()
        with self.assertRaises(Rejected):
            self.load()

    def test_noncanonical_origins_are_rejected_before_native_or_listen(self):
        invalid = ('https://console.example.invalid:443', 'https://CONSOLE.example.invalid',
                   'HTTPS://console.example.invalid', 'https://@console.example.invalid',
                   'https://:@console.example.invalid', 'https://console.example.invalid:018443',
                   'https://console.example.invalid?', 'https://console.example.invalid#',
                   'https://0x7f000001', 'https://example.123')
        for origin in invalid:
            self.data['origin'] = origin
            self.save()
            with self.subTest(origin=origin):
                with self.assertRaisesRegex(Rejected, '^SETTINGS_REJECTED$'):
                    self.load()
                with patch.object(console, 'Native') as native, patch.object(console, 'Server') as server:
                    with self.assertRaisesRegex(Rejected, '^SETTINGS_REJECTED$'):
                        console.create_server(self.path)
                    native.assert_not_called()
                    server.assert_not_called()
        for origin in ('https://console.example.invalid', 'https://console.example.invalid:18443',
                       'https://192.0.2.10', 'https://192.0.2.10:18443'):
            self.data['origin'] = origin
            self.save()
            with self.subTest(canonical=origin):
                self.assertEqual(self.load().origin, origin)
        self.data['server_endpoint'] = '@example.invalid:51820'
        self.save()
        with self.assertRaisesRegex(Rejected, '^SETTINGS_REJECTED$'):
            self.load()

    def retarget_database(self, name):
        target = self.f.root / name
        self.f.db.rename(target)
        self.f.db = target
        self.data['db'] = str(target)
        self.save()
        settings = self.load()
        self.assertEqual(settings.db, target)
        manager = self.f.manager()
        manager.verify()
        return manager

    def test_special_database_filenames_mutate_only_configured_database(self):
        from vpnchain.console import Backend
        for name in ('plain.sqlite', 'peers?copy.sqlite', 'peers#copy.sqlite', 'peers%3Fcopy.sqlite'):
            with self.subTest(filename=name):
                manager = self.retarget_database(name)
                # The buggy raw URI selects this existing same-schema decoy instead.
                decoy = self.f.root / ('peers?copy.sqlite' if '%' in name else 'peers')
                decoy.write_bytes(self.f.db.read_bytes())
                decoy.chmod(0o600)
                before = decoy.read_bytes()
                manager.mutate('disable', 'proof')
                self.assertEqual(self.f.row()['enabled'], 0)
                self.assertEqual(self.f.rt.peers, {fixtures.K1: fixtures.OWNER})
                self.assertNotIn(fixtures.K2.encode(), self.f.conf.read_bytes())
                self.assertEqual(next(r for r in Backend(manager).peers_with_activity()
                                      if r['name'] == 'proof')['enabled'], 0)
                manager.verify()
                self.assertEqual(decoy.read_bytes(), before)
                self.assertFalse((self.f.state / 'pending.json').exists())
                manager.mutate('enable', 'proof')
                decoy.unlink()

    def test_special_database_filenames_recover_only_configured_database(self):
        from vpnchain import active
        for name in ('plain.sqlite', 'peers?copy.sqlite', 'peers#copy.sqlite', 'peers%3Fcopy.sqlite'):
            for committed in (False, True):
                with self.subTest(filename=name, committed=committed):
                    manager = self.retarget_database(name)
                    before_config = self.f.conf.read_bytes()
                    original = active.replace_fd
                    def crash(*args):
                        if not committed:
                            original(*args)
                        raise SystemExit('PUBLIC-SIMULATED-CRASH')
                    context = (patch.object(manager, 'clear_journal', crash) if committed else
                               patch.object(active, 'replace_fd', crash))
                    with context, self.assertRaises(SystemExit):
                        manager.mutate('disable', 'proof')
                    expected_config = self.f.conf.read_bytes() if committed else before_config
                    expected_db = self.f.db.read_bytes()
                    decoy = self.f.root / ('peers?copy.sqlite' if '%' in name else 'peers')
                    decoy.write_bytes(expected_db)
                    decoy.chmod(0o600)
                    with fixtures.connect(decoy) as connection:
                        connection.execute("UPDATE peers SET notes='PUBLIC-DECOY'")
                    before = decoy.read_bytes()
                    self.assertTrue((self.f.state / 'pending.json').exists())
                    manager.recover()
                    self.assertEqual(self.f.db.read_bytes(), expected_db)
                    self.assertEqual(self.f.row()['enabled'], int(not committed))
                    self.assertEqual(self.f.conf.read_bytes(), expected_config)
                    self.assertEqual(self.f.rt.peers, {fixtures.K1: fixtures.OWNER} if committed else
                                     {fixtures.K1: fixtures.OWNER, fixtures.K2: fixtures.TEST})
                    self.assertEqual(decoy.read_bytes(), before)
                    self.assertFalse((self.f.state / 'pending.json').exists())
                    manager.verify()
                    if committed:
                        manager.mutate('enable', 'proof')
                    decoy.unlink()

    def native(self):
        native = self.f.rt
        native.guard = lambda: None
        native.call = lambda args: fixtures.K3
        native.issue = lambda: ('PUBLIC-PRIVATE-FIXTURE', fixtures.K3)
        return native

    def test_public_entrypoint_builds_loopback_server_and_full_html_lifecycle(self):
        import http.client
        import threading
        from urllib.parse import urlencode
        native = self.native()
        native.issue = lambda: ('PUBLIC-PRIVATE-FIXTURE', fixtures.K3)
        actual_server = console.Server
        requested = []
        def factory(address, handler):
            requested.append(address)
            return actual_server(('127.0.0.1', 0), handler)
        with patch.object(console, 'Native', return_value=native), patch.object(console, 'Server', factory):
            server = console.create_server(self.path)
        self.assertEqual(requested, [('127.0.0.1', 8080)])
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        def request(path, fields=None):
            connection = http.client.HTTPConnection(*server.server_address, timeout=3)
            headers = {'X-Console-User': 'operator', 'Origin': self.data['origin'],
                       'Content-Type': 'application/x-www-form-urlencoded'}
            connection.request('GET' if fields is None else 'POST', path,
                               None if fields is None else urlencode(fields), headers)
            response = connection.getresponse()
            result = response.status, dict(response.getheaders()), response.read()
            connection.close()
            return result
        try:
            status, _, body = request('/')
            self.assertEqual(status, 200)
            self.assertIn(b'action="/peers"', body)
            # Extract and submit the actual inherited HTML form's successful fields.
            from html.parser import HTMLParser
            class FormParser(HTMLParser):
                def __init__(self):
                    super().__init__()
                    self.active = False
                    self.select = None
                    self.fields = {}
                def handle_starttag(self, tag, attrs):
                    attrs = dict(attrs)
                    if tag == 'form':
                        self.active = attrs.get('action') == '/peers'
                    if not self.active:
                        return
                    if tag == 'input' and 'name' in attrs:
                        self.fields[attrs['name']] = attrs.get('value', '')
                    if tag == 'select':
                        self.select = attrs['name']
                    if tag == 'option' and self.select not in self.fields:
                        self.fields[self.select] = attrs['value']
                def handle_endtag(self, tag):
                    if tag == 'form':
                        self.active = False
                    if tag == 'select':
                        self.select = None
            form = FormParser()
            form.feed(body.decode())
            self.assertEqual(set(form.fields), {'name', 'address', 'platform', 'export_profile',
                                               'notes', 'server_public_key', 'server_endpoint'})
            form.fields.update(name='new', address='10.8.0.12/32')
            status, headers, body = request('/peers', form.fields)
            self.assertEqual(status, 200)
            self.assertIn(b'PUBLIC-PRIVATE-FIXTURE', body)
            self.assertIn(b'192.0.2.10:51820', body)
            self.assertEqual(headers['Cache-Control'], 'no-store')
            for action in ('disable', 'enable', 'delete'):
                self.assertEqual(request('/peers/new/' + action, {})[0], 303)
            self.assertIsNone(self.f.row('new'))
            status, _, body = request('/api/peers/proof/rotate', {})
            self.assertEqual(status, 200)
            self.assertNotIn(fixtures.K2, self.f.rt.peers)
            self.assertEqual(self.f.rt.peers[fixtures.K3], fixtures.TEST)
            self.assertIn(b'PUBLIC-PRIVATE-FIXTURE', body)
            self.assertEqual(self.f.rt.peers[fixtures.K1], fixtures.OWNER)
        finally:
            server.shutdown()
            server.server_close()
            thread.join()

    def test_startup_wrong_server_protected_identity_and_drift_never_listen(self):
        native = self.native()
        for kind in ('server-key', 'protected-key', 'live-drift', 'config-drift'):
            with self.subTest(kind=kind):
                native.call = lambda args: fixtures.K2 if kind == 'server-key' else fixtures.K3
                self.data['protected_peers'][0]['public_key'] = fixtures.K2 if kind == 'protected-key' else fixtures.K1
                self.save()
                native.peers = {fixtures.K1: fixtures.OWNER, fixtures.K2: fixtures.TEST}
                if kind == 'live-drift':
                    native.peers[fixtures.K3] = '10.8.0.99/32'
                self.f.conf.write_bytes(self.f.before if kind != 'config-drift' else self.f.before.replace(fixtures.K2.encode(), fixtures.K3.encode()))
                with patch.object(console, 'Native', return_value=native), patch.object(console, 'Server') as server:
                    with self.assertRaises(Rejected):
                        console.create_server(self.path)
                    server.assert_not_called()
                self.assertEqual(native.calls, [])

    def test_main_success_and_test_environment_denial_use_real_startup(self):
        native = self.native()
        actual_server = console.Server
        called = []
        class OneShotServer(actual_server):
            def serve_forever(self, poll_interval=0.5):
                called.append(self.server_address)
        def factory(address, handler):
            self.assertEqual(address, ('127.0.0.1', 8080))
            return OneShotServer(('127.0.0.1', 0), handler)
        with patch.object(console, 'Native', return_value=native), patch.object(console, 'Server', factory):
            old_umask = os.umask(0o077)
            try:
                self.assertEqual(console.main(['--settings', str(self.path)]), 0)
            finally:
                os.umask(old_umask)
        self.assertEqual(len(called), 1)
        with patch.dict(os.environ, {'VPNCHAIN_TEST_SEED': 'PUBLIC'}), patch.object(console, 'Native') as factory:
            with self.assertRaisesRegex(Rejected, 'TEST_MODE_FORBIDDEN'):
                console.create_server(self.path)
            factory.assert_not_called()

    def test_main_actual_module_missing_settings_is_sanitized(self):
        result = subprocess.run([sys.executable, '-m', 'vpnchain.console', '--settings', str(self.f.root / 'missing')],
                                capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, 'CONSOLE_START_FAILED\n')
        self.assertEqual(result.stderr, '')
        self.assertNotIn(str(self.f.root), result.stdout + result.stderr)


if __name__ == '__main__':
    unittest.main()
