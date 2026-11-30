"""Loopback fixture exercises the real stock handler and bounded backend seam."""
import http.client
import sys
import threading
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from vpnchain.webui import VpnchainWebUI
from vpnchain.console import Handler
ORIGIN = 'https://console.example.invalid:18443'
class Backend:
    label = 'active'
    def peers_with_activity(self): return []
    def create_peer(self, form): raise RuntimeError('PUBLIC-PRIVATE-MUST-NOT-ESCAPE')

class ServerTests(unittest.TestCase):
    def setUp(self):
        self.assertIsNotNone(Handler, 'bounded server seam missing')
        class TestHandler(Handler): pass
        TestHandler.origin = ORIGIN
        TestHandler.proxy_user = 'operator'
        TestHandler.app = VpnchainWebUI('unused', backend=Backend())
        self.http = ThreadingHTTPServer(('127.0.0.1',0), TestHandler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
    def tearDown(self):
        if hasattr(self,'http'):
            self.http.shutdown(); self.http.server_close(); self.thread.join()
    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(*self.http.server_address,timeout=3)
        conn.request(method,path,body,headers or {})
        r = conn.getresponse(); data=r.read(); result=(r.status,dict(r.getheaders()),data)
        conn.close(); return result
    def test_proxy_identity_required_on_ui_api_and_mutation(self):
        for path in ('/','/api/peers','/peers/proof/disable'):
            for method in ('GET','POST'):
                self.assertEqual(self.request(method,path)[0],403)
        status, headers, body = self.request('GET','/',headers={'X-Console-User':'operator'})
        self.assertEqual(status,200)
        self.assertIn(b'Create profile',body)
        self.assertEqual(headers['Cache-Control'],'no-store')
    def test_origin_size_and_errors_fail_closed(self):
        h={'X-Console-User':'operator','Content-Type':'application/x-www-form-urlencoded'}
        for origin in (None,'https://evil.invalid','null'):
            headers=h.copy()
            if origin: headers['Origin']=origin
            self.assertEqual(self.request('POST','/peers','name=proof',headers)[0],403)
        h['Origin']=ORIGIN
        status,headers,body=self.request('POST','/peers','name=proof',h)
        self.assertEqual(status,400)
        self.assertNotIn(b'PUBLIC-PRIVATE',body)
        self.assertEqual(self.request('POST','/peers','x'*9000,h)[0],413)

    def test_real_backend_add_disable_enable_rotate_delete_http_fixture(self):
        from test_manager import ManagerTests, K3, TEST
        from vpnchain.console import Backend as ActiveBackend
        fixture = ManagerTests('test_disable_preserves_owner_interface_and_inode')
        fixture.setUp()
        try:
            manager = fixture.manager(issue=lambda: ('PUBLIC-PRIVATE-FIXTURE',K3))
            self.http.RequestHandlerClass.app.backend=ActiveBackend(manager)
            h={'X-Console-User':'operator','Origin':ORIGIN,'Content-Type':'application/x-www-form-urlencoded'}
            status,headers,body=self.request('POST','/api/peers','name=new&address=10.8.0.12%2F32',h)
            self.assertEqual(status,201)
            self.assertIn(b'PUBLIC-PRIVATE-FIXTURE',body)
            self.assertIn('no-store',headers['Cache-Control'])
            self.assertEqual(fixture.rt.peers[K3],'10.8.0.12/32')
            for action in ('disable','enable','delete'):
                self.assertEqual(self.request('POST','/api/peers/new/'+action,'',h)[0],200)
            self.assertIsNone(fixture.row('new'))
        finally:
            fixture.tearDown()

    def test_duplicate_proxy_headers_and_cross_site_requests_denied(self):
        for extra, value in (('X-Console-User', 'operator'), ('Origin', ORIGIN)):
            conn = http.client.HTTPConnection(*self.http.server_address, timeout=3)
            conn.putrequest('POST', '/peers')
            for key, val in {'X-Console-User': 'operator', 'Origin': ORIGIN,
                             'Content-Type': 'application/x-www-form-urlencoded', 'Content-Length': '0'}.items():
                conn.putheader(key, val)
            conn.putheader(extra, value)
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 403)
            response.read()
            conn.close()
        h = {'X-Console-User': 'operator', 'Origin': ORIGIN,
             'Content-Type': 'application/x-www-form-urlencoded', 'Sec-Fetch-Site': 'cross-site'}
        self.assertEqual(self.request('POST', '/peers', '', h)[0], 403)
        self.http.RequestHandlerClass.proxy_user = None
        self.assertEqual(self.request('GET', '/', headers={'X-Console-User': 'operator'})[0], 403)

    def test_non_loopback_peer_cannot_use_proxy_header(self):
        from email.message import Message
        headers = Message()
        headers['X-Console-User'] = 'operator'
        from types import SimpleNamespace
        fake = SimpleNamespace(proxy_user='operator', headers=headers, client_address=('192.0.2.1', 1234))
        self.assertFalse(Handler._authorized(fake))

if __name__ == '__main__': unittest.main()
