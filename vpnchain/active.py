"""Bounded peer manager. Never print config, subprocess output or exception values."""
import fcntl
import json
import os
import re
import sqlite3
import stat
import ipaddress
import base64
from contextlib import contextmanager
from pathlib import Path
from vpnchain.peers import PeerAddResult, render_client_config

class Rejected(RuntimeError):
    pass


def require(condition, code):
    if not condition:
        raise Rejected(code)


def valid_key(value):
    try:
        decoded = base64.b64decode(value, validate=True)
        return len(decoded) == 32 and base64.b64encode(decoded).decode() == value
    except (ValueError, TypeError):
        return False


def valid_address(value):
    try:
        a = ipaddress.ip_interface(value)
        return str(a) == value and a.network.prefixlen == 32 and a.ip in ipaddress.ip_network('10.8.0.0/24') and 11 <= int(str(a.ip).split('.')[-1]) <= 253
    except ValueError:
        return False


def validate_input(name, form):
    require(isinstance(name, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', name), 'BAD_NAME')
    allowed = {'address', 'client_type', 'platform', 'export_profile', 'notes', 'server_public_key', 'server_endpoint'}
    require(set(form) <= allowed and all(isinstance(v, str) for v in form.values()), 'BAD_FIELDS')
    require(not form.get('server_public_key') and not form.get('server_endpoint'), 'SERVER_OVERRIDE_DENIED')
    if form.get('address'):
        require(valid_address(form['address']), 'BAD_ADDRESS')
    for field in ('client_type', 'platform'):
        require(re.fullmatch(r'[A-Za-z0-9_-]{1,32}', form.get(field) or 'generic'), 'BAD_METADATA')
    require(form.get('export_profile', 'amneziawg') in ('amneziawg', 'amneziawg-ios'), 'BAD_PROFILE')
    notes = form.get('notes', '')
    require(len(notes) <= 512 and all(ord(c) >= 32 and c not in '<>\"\u0027\\' for c in notes), 'BAD_NOTES')


def private_open(path, flags=os.O_RDONLY):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)
    s = os.fstat(fd)
    if not (stat.S_ISREG(s.st_mode) and s.st_nlink == 1 and s.st_uid == os.geteuid()
            and stat.S_IMODE(s.st_mode) == 0o600):
        os.close(fd)
        raise Rejected('UNSAFE_FILE')
    return fd


def read_fd(fd):
    os.lseek(fd, 0, os.SEEK_SET)
    data = os.read(fd, 1048577)
    require(len(data) <= 1048576, 'FILE_TOO_LARGE')
    return data


def replace_fd(fd, data):
    os.lseek(fd, 0, os.SEEK_SET)
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        require(n > 0, 'WRITE_FAILED')
        view = view[n:]
    os.ftruncate(fd, len(data))
    os.fsync(fd)


def sections(data):
    text = data.decode('ascii', 'surrogateescape')
    chunks = re.split(r'(?m)(?=^\[Peer\]\s*$)', text)
    # Preserve an original comment/blank preamble; never accept active fields before Interface.
    require(re.match(r'(?:[ \t]*(?:#[^\r\n]*)?\r?\n)*\[Interface\]\r?\n', chunks[0]), 'CONFIG_FORMAT')
    peers = {}
    for chunk in chunks[1:]:
        fields = {}
        for line in chunk.splitlines()[1:]:
            line = line.split('#', 1)[0].strip()
            if not line:
                continue
            key, sep, value = line.partition('=')
            require(sep and key.strip() not in fields, 'CONFIG_FORMAT')
            fields[key.strip()] = value.strip()
        require(set(fields) == {'PublicKey', 'AllowedIPs'}, 'UNSUPPORTED_PEER_FIELDS')
        key = fields['PublicKey']
        require(key not in peers, 'DUPLICATE_PEER')
        peers[key] = (fields['AllowedIPs'], chunk)
    return chunks[0], peers


class Manager:
    def __init__(self, db, config, state, runtime, *, issue=None,
                 server_public_key=None, server_endpoint=None, protected_peers):
        self.db, self.config, self.state = Path(db), Path(config), Path(state)
        self.runtime = runtime
        self.protected_peers = protected_peers
        require(bool(protected_peers), 'PROTECTION_REQUIRED')
        self.issue = issue
        self.server_public_key, self.server_endpoint = server_public_key, server_endpoint

    def check_protected(self, rows):
        for peer in self.protected_peers:
            require(any(all(row.get(k) == peer[k] for k in ('name', 'public_key', 'address'))
                        and row['enabled'] for row in rows), 'PROTECTED_IDENTITY_CHANGED')

    def check_snapshot(self, rows, blocks, live):
        expected = {r['public_key']: r['address'] for r in rows if r['enabled']}
        require(all(valid_key(r['public_key']) for r in rows) and
                len(expected) == sum(bool(r['enabled']) for r in rows), 'BAD_DB_KEYS')
        require(expected == live[1] == {k: v[0] for k, v in blocks.items()}, 'DRIFT')
        self.check_protected(rows)

    def verify(self):
        with self.locked():
            require(not (self.state / 'pending.json').exists(), 'PENDING_RECOVERY')
            dbfd = private_open(self.db)
            os.close(dbfd)
            fd = private_open(self.config)
            conn = sqlite3.connect(self.db.as_uri() + '?mode=ro', uri=True, timeout=1)
            conn.row_factory = sqlite3.Row
            try:
                inode = self.file_identity(fd)
                before = read_fd(fd)
                _, blocks = sections(before)
                self.check_snapshot(self.rows(conn), blocks, self.runtime.snapshot())
                self.require_config(fd, inode, before)
            finally:
                conn.close()
                os.close(fd)

    def rows(self, conn):
        return [dict(r) for r in conn.execute('SELECT * FROM peers ORDER BY id')]

    def sync_dir(self):
        fd = os.open(self.state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def journal(self, record):
        fd = os.open(self.state / 'pending.json', os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            data = json.dumps(record).encode()
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        finally:
            self.sync_dir()

    def clear_journal(self):
        (self.state / 'pending.json').unlink()
        self.sync_dir()

    def file_identity(self, fd):
        opened, named = os.fstat(fd), self.config.lstat()
        require((opened.st_dev, opened.st_ino) == (named.st_dev, named.st_ino), 'CONFIG_REPLACED')
        return [opened.st_dev, opened.st_ino]

    def require_config(self, fd, inode, expected):
        require(self.file_identity(fd) == inode, 'CONFIG_REPLACED')
        require(read_fd(fd) == expected, 'CONFIG_DRIFT')
        require(self.file_identity(fd) == inode, 'CONFIG_REPLACED')

    def restore(self, record, fd):
        require(self.file_identity(fd) == record['inode'], 'CONFIG_REPLACED')
        current = self.runtime.snapshot()
        keys = set(record['target_keys'])
        require(current[0] == record['live'][0] and
                {k: v for k, v in current[1].items() if k not in keys} ==
                {k: v for k, v in record['live'][1].items() if k not in keys}, 'ROLLBACK_DRIFT')
        raw = read_fd(fd).decode('ascii', 'surrogateescape')
        before, after = record['before'], record['after']
        cut = next((i for i, (a, b) in enumerate(zip(raw, after)) if a != b), min(len(raw), len(after)))
        require(raw in (before, after) or raw == after[:cut] + before[cut:], 'RECOVERY_CONFIG_DRIFT')
        # Fence the exact validated state, including an accepted partial write.
        expected = raw.encode('ascii', 'surrogateescape')
        # Remove newly introduced keys before reinstating an old AllowedIP owner.
        for key in sorted(keys, key=lambda k: k in record['live'][1]):
            self.require_config(fd, record['inode'], expected)
            self.runtime.set_peer(key, record['live'][1].get(key))
        self.require_config(fd, record['inode'], expected)
        replace_fd(fd, record['before'].encode('ascii', 'surrogateescape'))
        require(self.runtime.snapshot() == tuple(record['live']), 'ROLLBACK_VERIFY_FAILED')
        self.require_config(fd, record['inode'], record['before'].encode('ascii', 'surrogateescape'))

    def recover(self):
        with self.locked():
            path = self.state / 'pending.json'
            if not path.exists() and not path.is_symlink():
                return
            jfd = private_open(path)
            try:
                record = json.loads(read_fd(jfd))
            finally:
                os.close(jfd)
            fd = private_open(self.config, os.O_RDWR)
            conn = sqlite3.connect('file:' + str(self.db) + '?mode=rw', uri=True, timeout=1)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute('BEGIN IMMEDIATE')
                require(self.file_identity(fd) == record['inode'], 'CONFIG_REPLACED')
                rows = self.rows(conn)
                self.check_protected(rows)
                if rows == record['rows_after']:
                    require(read_fd(fd).decode('ascii', 'surrogateescape') == record['after'] and
                            self.runtime.snapshot() == tuple(record['live_after']), 'COMMITTED_DRIFT')
                else:
                    require(rows == record['rows_before'], 'RECOVERY_DB_DRIFT')
                    self.restore(record, fd)
                self.clear_journal()
            finally:
                conn.close()
                os.close(fd)

    @contextmanager
    def locked(self):
        for path in (self.db, self.config, self.state):
            require(path.is_absolute() and path.parent.resolve() == path.parent, 'UNSAFE_PATH')
            require(not (path.parent.stat().st_mode & 0o022), 'UNSAFE_PARENT')
        s = self.state.lstat()
        require(stat.S_ISDIR(s.st_mode) and s.st_uid == os.geteuid()
                and stat.S_IMODE(s.st_mode) == 0o700, 'UNSAFE_STATE')
        fd = os.open(self.state / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            check = os.fstat(fd)
            require(stat.S_ISREG(check.st_mode) and check.st_nlink == 1 and check.st_uid == os.geteuid() and stat.S_IMODE(check.st_mode) == 0o600, 'UNSAFE_LOCK')
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        except BlockingIOError:
            raise Rejected('BUSY') from None
        finally:
            os.close(fd)

    def mutate(self, action, name, form=None):
        try:
            return self._mutate(action, name, form)
        except Rejected:
            raise
        except Exception:
            raise Rejected('OPERATION_FAILED') from None

    def _mutate(self, action, name, form=None):
        require(action in ('add', 'rotate', 'enable', 'disable', 'remove'), 'BAD_ACTION')
        form = form or {}
        validate_input(name, form)
        with self.locked():
            require(not (self.state / 'pending.json').exists(), 'PENDING_RECOVERY')
            dbfd = private_open(self.db)
            os.close(dbfd)
            fd = private_open(self.config, os.O_RDWR)
            conn = sqlite3.connect('file:' + str(self.db) + '?mode=rw', uri=True, timeout=1)
            conn.row_factory = sqlite3.Row
            try:
                conn.execute('BEGIN IMMEDIATE')
                inode = self.file_identity(fd)
                before = read_fd(fd)
                head, blocks = sections(before)
                rows = self.rows(conn)
                live = self.runtime.snapshot()
                self.check_snapshot(rows, blocks, live)
                target = next((r for r in rows if r['name'] == name), None)
                original = target.copy() if target else None
                private = None
                if action == 'add':
                    require(target is None, 'DUPLICATE_NAME')
                    require(self.issue is not None, 'BROKER_NOT_READY')
                    used = {r['address'] for r in rows}
                    address = form.get('address') or next((f'10.8.0.{n}/32' for n in range(11, 254)
                                                          if f'10.8.0.{n}/32' not in used), None)
                    require(address is not None and address not in used, 'ADDRESS_UNAVAILABLE')
                    private, public = self.issue()
                    require(valid_key(public), 'BAD_ISSUED_PUBLIC_KEY')
                    conn.execute('INSERT INTO peers(name,public_key,address,client_type,platform,export_profile,notes) VALUES(?,?,?,?,?,?,?)',
                                 (name, public, address, form.get('client_type', 'client'),
                                  form.get('platform', 'generic'), form.get('export_profile', 'amneziawg'), form.get('notes')))
                    target = dict(conn.execute('SELECT * FROM peers WHERE name=?', (name,)).fetchone())
                require(target is not None, 'NOT_FOUND')
                require(not any(target['name'] == p['name'] or target['public_key'] == p['public_key'] or
                                target['address'] == p['address'] for p in self.protected_peers), 'PROTECTED_PEER')
                if action == 'rotate':
                    require(self.issue is not None, 'BROKER_NOT_READY')
                    private, public = self.issue()
                    require(valid_key(public), 'BAD_ISSUED_PUBLIC_KEY')
                    conn.execute('UPDATE peers SET public_key=?,enabled=1,disabled_at=NULL WHERE id=?', (public, target['id']))
                    target = dict(conn.execute('SELECT * FROM peers WHERE name=?', (name,)).fetchone())
                enabled = action in ('add', 'rotate', 'enable')
                if action not in ('add', 'rotate', 'remove') and bool(target['enabled']) == enabled:
                    return target
                oldkey = original['public_key'] if original else target['public_key']
                after = (head + ''.join(v[1] for k, v in blocks.items() if k != oldkey)).encode('ascii', 'surrogateescape')
                if enabled:
                    after += f"\n[Peer]\nPublicKey = {target['public_key']}\nAllowedIPs = {target['address']}\n".encode('ascii', 'surrogateescape')
                if action == 'remove':
                    conn.execute('DELETE FROM peers WHERE id=?', (target['id'],))
                else:
                    conn.execute("UPDATE peers SET enabled=?, disabled_at=CASE WHEN ? THEN NULL ELSE datetime('now') END WHERE id=?", (int(enabled), int(enabled), target['id']))
                desired = {r['public_key']: r['address'] for r in self.rows(conn) if r['enabled']}
                record = dict(before=before.decode('ascii', 'surrogateescape'), after=after.decode('ascii', 'surrogateescape'), inode=inode,
                              live=live, live_after=(live[0], desired), rows_before=rows, rows_after=self.rows(conn),
                              target_keys=list({oldkey, target['public_key']}))
                self.journal(record)
                # No native mutation or rollback is safe on unknown config drift.
                # Keep the intent for guarded operator recovery instead.
                self.require_config(fd, inode, before)
                try:
                    if action == 'rotate':
                        self.runtime.set_peer(oldkey, None)
                    self.runtime.set_peer(target['public_key'], target['address'] if enabled else None)
                    self.require_config(fd, inode, before)
                    replace_fd(fd, after)
                    require(self.file_identity(fd) == record['inode'] and read_fd(fd) == after and
                            self.runtime.snapshot() == (live[0], desired), 'APPLY_VERIFY_FAILED')
                    conn.commit()
                except Exception:
                    conn.rollback()
                    require(self.rows(conn) == record['rows_before'], 'COMMIT_STATE_UNCERTAIN')
                    try:
                        self.restore(record, fd)
                        self.clear_journal()
                    except Exception:
                        raise Rejected('ROLLBACK_REQUIRES_RECOVERY') from None
                    raise Rejected('APPLY_ROLLED_BACK') from None
                self.clear_journal()
                if private:
                    config = render_client_config(target, private, server_public_key=self.server_public_key,
                                                  server_endpoint=self.server_endpoint)
                    return PeerAddResult(target, '', config)
                return target
            finally:
                conn.close()
                os.close(fd)
