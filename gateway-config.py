#!/usr/bin/env python3
"""Validate untrusted configuration before interpolating nft syntax."""
import ipaddress
import json
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


def config(env):
    if env.get('SOCKS5_PROXY'):
        raw = env['SOCKS5_PROXY']
        if not raw.startswith('socks5://'):
            raise ValueError('SOCKS5 scheme required')
        if '@' not in raw:
            fields = raw[len('socks5://'):].split(':', 3)
            if len(fields) != 4:
                raise ValueError('invalid SOCKS5 URI')
            hostname, port, user, password = map(unquote, fields)
        else:
            parsed = urlsplit(raw)
            if parsed.path or parsed.query or parsed.fragment:
                raise ValueError('unexpected SOCKS5 URI components')
            hostname, port = parsed.hostname, parsed.port
            user, password = unquote(parsed.username or ''), unquote(parsed.password or '')
        # Bootstrap must not resolve the proxy through Docker/host DNS.
        try:
            host = str(ipaddress.IPv4Address(hostname))
        except ipaddress.AddressValueError:
            if not hostname or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for c in hostname):
                raise ValueError('invalid proxy hostname')
            host = str(ipaddress.IPv4Address(env.get('SOCKS5_BOOTSTRAP_IP', '')))
    else:
        host, port = env['SOCKS5_HOST'], env['SOCKS5_PORT']
        user, password = env['SOCKS5_USER'], env['SOCKS5_PASS']
    host = str(ipaddress.IPv4Address(host))
    port = int(port)
    if not 1 <= port <= 65535:
        raise ValueError('port out of range')
    if not all(1 <= len(s.encode()) <= 255 for s in (user, password)):
        raise ValueError('SOCKS5 credentials must contain 1..255 bytes')
    return host, port, 'socks5://' + quote(user, safe='') + ':' + quote(password, safe='') + f'@{host}:{port}'


def main():
    try:
        host, port, proxy = config(os.environ)
    except (KeyError, ValueError, TypeError):
        raise SystemExit('Invalid SOCKS5 configuration (IPv4, port, nonempty credentials required)') from None
    ports = [int(p) for p in os.environ['DEV_PORTS'].split(',') if p]
    if not ports or any(not 1024 <= p <= 65535 for p in ports):
        raise SystemExit('DEV_PORTS must contain unprivileged TCP ports')
    Path('/run/dev-ports').write_text(', '.join(map(str, ports)))
    Path('/run/proxy-address').write_text(f'{host} {port}\n')
    path = Path('/run/tunnel.yaml')
    path.unlink(missing_ok=True)
    with path.open('x') as stream:
        stream.write('device: tun://tun0\nloglevel: silent\nproxy: ' + json.dumps(proxy) + '\n')
    path.chmod(0o600)
    os.chown(path, 65532, 65532)
    probe = Path('/run/country-curl.conf')
    probe.unlink(missing_ok=True)
    with probe.open('x') as stream:
        stream.write('proxy = ' + json.dumps(proxy.replace('socks5://', 'socks5h://', 1)) + '\n')
    probe.chmod(0o600)
    os.chown(probe, 65532, 65532)


if __name__ == '__main__':
    main()
