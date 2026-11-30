"""Real Chromium native form POST; synthetic SQLite/AWG, optional local nginx/TLS.

Install playwright (no browser download needed when system Chromium is present).
Set VPNCHAIN_NGINX_BINARY to an extracted/local nginx binary if not on PATH.
No Origin/Referer override, security disabling flag, live Docker or server access.
"""
import base64
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import ssl
import subprocess
import threading
import time

import pytest

from vpnchain.console import Backend, Handler, Server
from vpnchain.webui import VpnchainWebUI
import test_manager as fixtures

TEMPLATE = Path(__file__).resolve().parents[1] / 'docs/v2/console-proxy.conf.template'


def test_response_policy_backend_and_proxy_preserve_same_origin():
    source = (Path(__file__).resolve().parents[1] / 'vpnchain/console.py').read_text()
    assert "self.send_header('Referrer-Policy', 'same-origin')" in source
    template = TEMPLATE.read_text()
    assert 'add_header Referrer-Policy same-origin always;' in template
    assert 'proxy_hide_header Referrer-Policy;' in template
    assert 'proxy_set_header Origin' not in template
    assert 'proxy_set_header X-Console-User $remote_user;' in template


def test_chromium_serialization_matches_accepted_settings_origins():
    from vpnchain.active import Rejected
    from vpnchain.console_settings import checked_endpoint
    playwright = pytest.importorskip('playwright.sync_api')
    chromium = shutil.which('chromium') or shutil.which('google-chrome')
    if not chromium:
        pytest.skip('system Chromium unavailable')
    canonical = ['https://console.example.invalid', 'https://console.example.invalid:18443',
                 'https://192.0.2.10', 'https://192.0.2.10:18443']
    rejected = ['https://console.example.invalid:443', 'https://CONSOLE.example.invalid',
                'HTTPS://console.example.invalid', 'https://@console.example.invalid',
                'https://:@console.example.invalid', 'https://console.example.invalid:018443',
                'https://console.example.invalid?', 'https://console.example.invalid#',
                'https://0x7f000001', 'https://example.123']
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chromium, headless=True,
                                     args=['--disable-background-networking'])
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.abort())
            values = page.evaluate('''urls => urls.map(url => {
                try { return new URL(url).origin; } catch { return null; }
            })''', canonical + rejected)
            assert values[:len(canonical)] == canonical
            for origin in canonical:
                assert checked_endpoint(origin, origin=True) == origin
            for origin in rejected:
                with pytest.raises(Rejected):
                    checked_endpoint(origin, origin=True)
            print(json.dumps(dict(chromium=browser.version, settings_origins=canonical + rejected,
                                  serialized_origins=values), sort_keys=True))
        finally:
            browser.close()


@pytest.mark.parametrize('mode', ['backend', 'https-proxy'])
def test_chromium_native_html_create_without_origin_override(tmp_path, mode):
    playwright = pytest.importorskip('playwright.sync_api')
    chromium = shutil.which('chromium') or shutil.which('google-chrome')
    if not chromium:
        pytest.skip('system Chromium unavailable')
    nginx = os.environ.get('VPNCHAIN_NGINX_BINARY') or shutil.which('nginx')
    if mode == 'https-proxy' and not nginx:
        pytest.skip('local nginx unavailable')
    fixture = fixtures.ManagerTests('test_disable_preserves_owner_interface_and_inode')
    fixture.setUp()
    observed = []
    class BrowserHandler(Handler):
        proxy_user = 'operator'
        def do_POST(self):
            observed.append({'origin': self.headers.get_all('Origin'),
                             'sec_fetch_site': self.headers.get('Sec-Fetch-Site'),
                             'proxy_user': self.headers.get_all('X-Console-User')})
            return super().do_POST()
    BrowserHandler.app = VpnchainWebUI(fixture.db, backend=Backend(
        fixture.manager(issue=lambda: ('PUBLIC-PRIVATE-FIXTURE', fixtures.K3),
                        server_public_key=fixtures.K1, server_endpoint='192.0.2.10:51820')))
    backend = Server(('127.0.0.1', 0), BrowserHandler)
    thread = threading.Thread(target=backend.serve_forever, daemon=True)
    thread.start()
    process = None
    try:
        origin = f'http://127.0.0.1:{backend.server_port}'
        if mode == 'https-proxy':
            # Ephemeral local-only nginx process, no system service/install/reload.
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            origin = f'https://127.0.0.1:{port}'
            cert, key = tmp_path / 'cert.pem', tmp_path / 'key.pem'
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-days', '1', '-subj', '/CN=localhost', '-keyout', str(key), '-out', str(cert)],
                           capture_output=True, check=True, timeout=15)
            passwd = tmp_path / 'htpasswd'
            # Public synthetic fixture, not an operator credential.
            hashed = subprocess.check_output(['openssl', 'passwd', '-apr1', '-salt', 'fixture', 'PUBLIC-FIXTURE'], text=True).strip()
            passwd.write_text('operator:' + hashed + '\n')
            passwd.chmod(0o600)
            block = TEMPLATE.read_text().replace('listen 18443 ssl;', f'listen 127.0.0.1:{port} ssl;')
            block = block.replace('/etc/vpnchain/tls/fullchain.pem', str(cert)).replace('/etc/vpnchain/tls/privkey.pem', str(key))
            block = block.replace('/etc/vpnchain/proxy.htpasswd', str(passwd))
            block = block.replace('127.0.0.1:8080', f'127.0.0.1:{backend.server_port}')
            config = tmp_path / 'nginx.conf'
            config.write_text(f'daemon off; master_process off; pid {tmp_path}/nginx.pid;\n'
                              f'error_log {tmp_path}/error.log; events {{}}\nhttp {{ access_log off; '
                              f'client_body_temp_path {tmp_path}/body; proxy_temp_path {tmp_path}/proxy; '
                              f'fastcgi_temp_path {tmp_path}/fastcgi; uwsgi_temp_path {tmp_path}/uwsgi; scgi_temp_path {tmp_path}/scgi;\n' + block + '\n}\n')
            check = subprocess.run([nginx, '-t', '-p', str(tmp_path), '-c', str(config)], capture_output=True, timeout=5)
            assert check.returncode == 0, 'synthetic nginx config validation failed'
            process = subprocess.Popen([nginx, '-p', str(tmp_path), '-c', str(config)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            deadline = time.monotonic() + 5
            while True:
                try:
                    with socket.create_connection(('127.0.0.1', port), timeout=0.2):
                        break
                except OSError:
                    assert process.poll() is None and time.monotonic() < deadline, 'local nginx did not become ready'
                    time.sleep(0.05)
            conn = http.client.HTTPSConnection('127.0.0.1', port, context=ssl._create_unverified_context(), timeout=3)
            conn.request('GET', '/', headers={'X-Console-User': 'operator'})
            response = conn.getresponse()
            assert response.status == 401  # forged identity never bypasses proxy auth
            response.read()
            conn.close()
        BrowserHandler.origin = origin
        with playwright.sync_playwright() as pw:
            browser = pw.chromium.launch(executable_path=chromium, headless=True,
                                         args=['--disable-background-networking'])
            try:
                context = browser.new_context(ignore_https_errors=mode == 'https-proxy',
                    http_credentials={'username': 'operator', 'password': 'PUBLIC-FIXTURE'},
                    extra_http_headers={'X-Console-User': 'attacker' if mode == 'https-proxy' else 'operator'})
                context.route('**/*', lambda route: route.continue_() if route.request.url.startswith(origin + '/') else route.abort())
                page = context.new_page()
                response = page.goto(origin + '/')
                assert response.status == 200
                policies = [h['value'] for h in response.headers_array() if h['name'].lower() == 'referrer-policy']
                page.locator('input[name=name]').fill('browser-profile')
                page.locator('input[name=address]').fill('10.8.0.12/32')
                with page.expect_navigation() as navigation:
                    page.locator('form[action="/peers"] button').click()
                created = navigation.value
                result = dict(mode=mode, chromium=browser.version, policies=policies,
                              response_status=created.status, observed=observed)
                print(json.dumps(result, sort_keys=True))
                assert observed == [{'origin': [origin], 'sec_fetch_site': 'same-origin', 'proxy_user': ['operator']}]
                assert created.status == 200
                assert policies == ['same-origin']
                assert 'PUBLIC-PRIVATE-FIXTURE' in page.locator('#config').input_value()
                assert fixture.row('browser-profile')['public_key'] == fixtures.K3
                assert fixture.rt.peers[fixtures.K3] == '10.8.0.12/32'
                assert fixtures.K3.encode() in fixture.conf.read_bytes()
                assert fixture.rt.peers[fixtures.K1] == fixtures.OWNER
                assert not (fixture.state / 'pending.json').exists()
                context.close()
            finally:
                browser.close()
    finally:
        if process is not None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        backend.shutdown()
        backend.server_close()
        thread.join()
        fixture.tearDown()
