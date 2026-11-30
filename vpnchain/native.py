"""Fixed native AWG bridge; private material stays in captured pipes/memory."""
import hashlib
import os
import re
import subprocess
import base64
from .active import Rejected, require, valid_key, valid_address


class Native:
    def __init__(self, *, container_id, run=subprocess.run):
        require(isinstance(container_id, str) and re.fullmatch(r'[0-9a-f]{64}', container_id), 'BAD_CONTAINER_ID')
        self.container_id = container_id
        self.run = run

    def call(self, args, data=None):
        try:
            result = self.run(['/usr/bin/docker', *args], input=data, capture_output=True,
                              text=True, timeout=5, check=False,
                              env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL':'C'})
            require(result.returncode == 0 and len(result.stdout) <= 1048576, 'NATIVE_FAILED')
            return result.stdout
        except Exception:
            raise Rejected('NATIVE_FAILED') from None

    def guard(self):
        identity = self.call(['inspect', '-f', '{{.Id}} {{.State.Pid}} {{.State.StartedAt}} {{.State.Running}}', self.container_id]).strip()
        fields = identity.split()
        require(len(fields) == 4 and fields[0] == self.container_id and fields[1].isdigit()
                and int(fields[1]) > 0 and fields[3] == 'true', 'VPN_IDENTITY_CHANGED')

    def snapshot(self):
        self.guard()
        data = self.call(['exec', self.container_id, 'awg', 'showconf', 'awg0'])
        chunks = re.split(r'(?m)(?=^\[Peer\]\s*$)', data)
        require(chunks[0].startswith('[Interface]\n'), 'LIVE_FORMAT')
        peers = {}
        for chunk in chunks[1:]:
            fields = {}
            for line in chunk.splitlines()[1:]:
                if not line.strip(): continue
                k, sep, v = line.partition('=')
                require(sep and k.strip() not in fields, 'LIVE_FORMAT')
                fields[k.strip()] = v.strip()
            require({'PublicKey','AllowedIPs'} <= set(fields) <= {'PublicKey','AllowedIPs','Endpoint'}, 'UNSUPPORTED_LIVE_PEER')
            key, address = fields['PublicKey'], fields['AllowedIPs']
            require(valid_key(key) and key not in peers, 'LIVE_FORMAT')
            peers[key] = address
        # Interface secret never leaves this hash projection. Endpoint is dynamic and irrelevant to AllowedIPs.
        return (hashlib.sha256(chunks[0].strip().encode()).hexdigest(), peers)

    def set_peer(self, key, address):
        require(valid_key(key) and (address is None or valid_address(address) or address == '10.8.0.10/32'), 'BAD_NATIVE_TARGET')
        self.guard()
        args = ['exec', self.container_id, 'awg', 'set', 'awg0', 'peer', key]
        args += ['remove'] if address is None else ['allowed-ips', address]
        self.call(args)

    def issue(self):
        require(not any(k.startswith('VPNCHAIN_TEST_') for k in os.environ), 'TEST_MODE_FORBIDDEN')
        self.guard()
        private = self.call(['exec', self.container_id, 'awg', 'genkey']).strip()
        require(valid_key(private) and len(set(base64.b64decode(private))) >= 8, 'INVALID_NATIVE_KEY')
        public = self.call(['exec', '-i', self.container_id, 'awg', 'pubkey'], private + '\n').strip()
        require(valid_key(public) and len(set(base64.b64decode(public))) >= 8 and public != private, 'INVALID_NATIVE_KEY')
        return private, public
