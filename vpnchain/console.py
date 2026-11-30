"""Existing UI, bounded live backend, no credential in argv/environment."""
import json
import os
import sqlite3
from http import HTTPStatus
from http.server import ThreadingHTTPServer
from pathlib import Path
from vpnchain.webui import VpnchainRequestHandler, VpnchainWebUI
from .active import Manager, Rejected, require, private_open
from .native import Native

class Backend:
    label = 'active-awg0'
    def __init__(self, manager):
        self.manager = manager
    def peers_with_activity(self):
        m = self.manager
        with m.locked():
            require(not (m.state / 'pending.json').exists(), 'PENDING_RECOVERY')
            fd = private_open(m.db)
            os.close(fd)
            c = sqlite3.connect(m.db.as_uri() + '?mode=ro', uri=True, timeout=1)
            c.row_factory = sqlite3.Row
            try:
                return m.rows(c)
            finally:
                c.close()
    def create_peer(self, form):
        require(all(len(v) == 1 for v in form.values()) and 'name' in form, 'BAD_FIELDS')
        values = {k: v[0] for k,v in form.items()}
        name = values.pop('name')
        return self.manager.mutate('add', name, values)
    def set_peer_enabled(self, name, enabled):
        try: self.manager.mutate('enable' if enabled else 'disable', name)
        except Rejected as e:
            if str(e) == 'NOT_FOUND': return False
            raise
        return True
    def delete_peer(self, name):
        try: self.manager.mutate('remove', name)
        except Rejected as e:
            if str(e) == 'NOT_FOUND': return False
            raise
        return True

class Handler(VpnchainRequestHandler):
    # Explicitly set by create_server; unset classes never authorize a request.
    proxy_user: str | None = None
    origin: str | None = None
    def _authorized(self):
        return bool(self.proxy_user) and self.client_address[0] == '127.0.0.1' and self.headers.get_all('X-Console-User') == [self.proxy_user]
    def _auth_required(self):
        self.send_error(HTTPStatus.FORBIDDEN, 'ACCESS_DENIED')
    def end_headers(self):
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        super().end_headers()
    def do_GET(self):
        try: super().do_GET()
        except Exception: self.send_error(HTTPStatus.SERVICE_UNAVAILABLE, 'BACKEND_UNAVAILABLE')
    def do_POST(self):
        if not self._authorized(): return self._auth_required()
        if (not self.origin or self.headers.get_all('Origin') != [self.origin] or
                self.headers.get('Sec-Fetch-Site', 'same-origin') not in ('same-origin', 'none')):
            return self.send_error(HTTPStatus.FORBIDDEN, 'ORIGIN_DENIED')
        try:
            lengths = self.headers.get_all('Content-Length') or []
            require(len(lengths) == 1 and lengths[0].isdigit() and not self.headers.get('Transfer-Encoding'), 'BAD_LENGTH')
            length = int(lengths[0])
            if length > 8192: return self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, 'BODY_TOO_LARGE')
            require(self.headers.get('Content-Type','').split(';')[0] in ('application/json','application/x-www-form-urlencoded'), 'BAD_TYPE')
            path = self.path.split('?',1)[0]
            if path.startswith('/api/peers/') and path.endswith('/rotate'):
                parts = path.split('/')
                require(len(parts) == 5, 'BAD_PATH')
                result = self.app.backend.manager.mutate('rotate', parts[3])
                return self._json({'peer':result.peer,'client_config':result.client_config})
            return self._route_post(path, self._form())
        except Exception:
            # Never stringify lower-layer exceptions, submitted values or subprocess output.
            return self.send_error(HTTPStatus.BAD_REQUEST, 'REQUEST_REJECTED')
    def setup(self):
        super().setup()
        self.connection.settimeout(10)

class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 8


def create_server(settings_path):
    from .console_settings import Settings
    settings = Settings.load(settings_path)
    require(not any(k.startswith('VPNCHAIN_TEST_') for k in os.environ), 'TEST_MODE_FORBIDDEN')
    native = Native(container_id=settings.container_id)
    native.guard()
    public = native.call(['exec', settings.container_id, 'awg', 'show', 'awg0', 'public-key']).strip()
    require(public == settings.server_public_key, 'SERVER_IDENTITY_CHANGED')
    manager = Manager(settings.db, settings.config, settings.state, native, issue=native.issue,
                      server_public_key=settings.server_public_key, server_endpoint=settings.server_endpoint,
                      protected_peers=settings.protected_peers)
    manager.recover()
    manager.verify()
    class ConfiguredHandler(Handler):
        pass
    ConfiguredHandler.origin = settings.origin
    ConfiguredHandler.proxy_user = settings.proxy_user
    ConfiguredHandler.app = VpnchainWebUI(settings.db, backend=Backend(manager))
    return Server(('127.0.0.1', 8080), ConfiguredHandler)


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Bounded native AWG console behind an authenticated local proxy')
    parser.add_argument('--settings', required=True, help='Absolute private JSON settings path')
    args = parser.parse_args(argv)
    os.umask(0o077)
    try:
        with create_server(args.settings) as server:
            server.serve_forever()
    except Exception:
        print('CONSOLE_START_FAILED', flush=True)
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
