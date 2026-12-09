#!/usr/bin/env python3
"""Validate untrusted configuration before interpolating nft syntax."""
import ipaddress
import json
import os
from pathlib import Path
from urllib.parse import quote


def config(env):
    host = str(ipaddress.IPv4Address(env['SOCKS5_HOST']))
    port = int(env['SOCKS5_PORT'])
    if not 1 <= port <= 65535:
        raise ValueError('port out of range')
    user, password = env['SOCKS5_USER'], env['SOCKS5_PASS']
    if not all(1 <= len(s.encode()) <= 255 for s in (user, password)):
        raise ValueError('SOCKS5 credentials must contain 1..255 bytes')
    return host, port, 'socks5://' + quote(user, safe='') + ':' + quote(password, safe='') + f'@{host}:{port}'


def main():
    try:
        host, port, proxy = config(os.environ)
    except (KeyError, ValueError):
        raise SystemExit('Invalid SOCKS5 configuration (IPv4, port, nonempty credentials required)') from None
    Path('/run/proxy-address').write_text(f'{host} {port}\n')
    path = Path('/run/tunnel.yaml')
    path.unlink(missing_ok=True)
    with path.open('x') as stream:
        stream.write('device: tun://tun0\nloglevel: silent\nproxy: ' + json.dumps(proxy) + '\n')
    path.chmod(0o600)
    os.chown(path, 65532, 65532)


if __name__ == '__main__':
    main()
