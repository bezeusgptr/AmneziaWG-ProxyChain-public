"""Explicit fail-closed deployment settings; never infer identity from environment."""
import ipaddress
import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .active import Rejected, private_open, read_fd, require, valid_key, validate_input


def checked_path(value, *, directory=False):
    require(isinstance(value, str), 'BAD_PATH')
    path = Path(value)
    require(path.is_absolute() and str(path) == value and path.resolve(strict=True) == path, 'UNSAFE_PATH')
    require(not (path.parent.stat().st_mode & 0o022), 'UNSAFE_PARENT')
    if directory:
        info = path.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and stat.S_IMODE(info.st_mode) == 0o700, 'UNSAFE_STATE')
    else:
        fd = private_open(path)
        os.close(fd)
    return path


def valid_host(host):
    if not host or len(host) > 253:
        return False
    if re.fullmatch(r'[0-9.]+', host):
        try:
            return str(ipaddress.IPv4Address(host)) == host
        except ValueError:
            return False
    return all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', label)
               for label in host.split('.'))


def checked_endpoint(value, *, origin=False):
    require(isinstance(value, str) and value.isascii() and not any(c.isspace() for c in value), 'BAD_ENDPOINT')
    url = urlsplit(value if origin else '//' + value)
    require(url.username is None and url.password is None and not url.path and not url.query
            and not url.fragment and valid_host(url.hostname), 'BAD_ENDPOINT')
    require((url.scheme == 'https') if origin else not url.scheme, 'BAD_ENDPOINT')
    require((url.port is not None or origin) and 1 <= (url.port or 443) <= 65535, 'BAD_ENDPOINT')
    require(url.port != 0 and not url.netloc.endswith(':'), 'BAD_ENDPOINT')
    if origin:
        # Match the browser's serialized origin, not merely a parseable URL.
        host = url.hostname or ''
        numeric_tail = re.fullmatch(r'(?:[0-9]+|0[xX][0-9a-fA-F]+)', host.split('.')[-1])
        require(not numeric_tail or re.fullmatch(r'[0-9.]+', host), 'BAD_ENDPOINT')
        canonical = 'https://' + host + (f':{url.port}' if url.port not in (None, 443) else '')
        require(value == canonical, 'BAD_ENDPOINT')
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, 'DUPLICATE_SETTING')
        result[key] = value
    return result


@dataclass(frozen=True)
class Settings:
    origin: str
    proxy_user: str
    db: Path
    config: Path
    state: Path
    container_id: str
    server_public_key: str
    server_endpoint: str
    protected_peers: list[dict]

    @classmethod
    def load(cls, path):
        try:
            return cls._load(path)
        except Exception:
            # All file, parse and validation errors share a fixed, non-sensitive receipt.
            raise Rejected('SETTINGS_REJECTED') from None

    @classmethod
    def _load(cls, path):
        path = checked_path(str(path))
        fd = private_open(path)
        try:
            data = json.loads(read_fd(fd), object_pairs_hook=unique_object)
        finally:
            os.close(fd)
        require(isinstance(data, dict) and set(data) == set(cls.__dataclass_fields__), 'BAD_SETTINGS')
        checked_endpoint(data['origin'], origin=True)
        checked_endpoint(data['server_endpoint'])
        require(isinstance(data['proxy_user'], str) and
                re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', data['proxy_user']), 'BAD_PROXY_USER')
        require(isinstance(data['container_id'], str) and
                re.fullmatch(r'[0-9a-f]{64}', data['container_id']), 'BAD_CONTAINER_ID')
        require(valid_key(data['server_public_key']), 'BAD_SERVER_KEY')
        for field in ('db', 'config', 'state'):
            data[field] = checked_path(data[field], directory=field == 'state')
        require(data['db'] != data['config'] and not os.path.samefile(data['db'], data['config']), 'PATH_ALIAS')
        peers = data['protected_peers']
        require(isinstance(peers, list) and 1 <= len(peers) <= 253, 'PROTECTION_REQUIRED')
        for peer in peers:
            require(isinstance(peer, dict) and set(peer) == {'name', 'public_key', 'address'}, 'BAD_PROTECTION')
            validate_input(peer['name'], {})
            require(valid_key(peer['public_key']), 'BAD_PROTECTION')
            address = ipaddress.ip_interface(peer['address'])
            require(str(address) == peer['address'] and address.network.prefixlen == 32
                    and address.ip in ipaddress.ip_network('10.8.0.0/24')
                    and 2 <= int(str(address.ip).split('.')[-1]) <= 253, 'BAD_PROTECTION')
        for field in ('name', 'public_key', 'address'):
            require(len({p[field] for p in peers}) == len(peers), 'DUPLICATE_PROTECTION')
        return cls(**data)
