#!/usr/bin/env python3
"""Validate untrusted configuration before interpolating nft syntax."""
import ipaddress
import json
import os
import re
import socket
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit


class ProxyNotResolved(ValueError):
    pass


def proxy_hostname(env):
    """The proxy host name of a SOCKS5_PROXY URI, or None for an IPv4 literal / split config."""
    if not env.get('SOCKS5_PROXY'):
        return None
    hostname = _parse(env['SOCKS5_PROXY'])[0]
    try:
        ipaddress.IPv4Address(hostname)
        return None
    except ipaddress.AddressValueError:
        return _checked_hostname(hostname)


def _checked_hostname(hostname):
    if not hostname or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-' for c in hostname):
        raise ValueError('invalid proxy hostname')
    return hostname


def _parse(raw):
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
    return hostname, port, user, password


def config(env):
    if env.get('SOCKS5_PROXY'):
        hostname, port, user, password = _parse(env['SOCKS5_PROXY'])
        try:
            host = str(ipaddress.IPv4Address(hostname))
        except ipaddress.AddressValueError:
            _checked_hostname(hostname)
            # The gateway never resolves names: the launcher pins the address.
            if not env.get('SOCKS5_RESOLVED_IP'):
                raise ProxyNotResolved('proxy host name needs a launcher-resolved address; start the gateway through the launcher')
            host = str(ipaddress.IPv4Address(env['SOCKS5_RESOLVED_IP']))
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


def mihomo_config(host, port, user, password, intermediate=None, check=False):
    """A profile-local Mihomo route. Linux TUN setup is owned by the gateway entrypoint."""
    listener = rule = ''
    selected = ''
    dialer = ''
    if intermediate:
        if check:
            listener = 'socks-port: 7891\n'
            rule = '  - IN-PORT,7891,selected-intermediate\n'
        intermediate = dict(intermediate)
        intermediate['name'] = 'selected-intermediate'
        intermediate.pop('dialer-proxy', None)
        selected = '  - ' + json.dumps(intermediate, ensure_ascii=False, separators=(',', ':')) + '\n'
        dialer = '    dialer-proxy: selected-intermediate\n'
    level = 'info' if listener else 'silent'
    return (listener + f"mode: rule\nlog-level: {level}\nallow-lan: false\n"
            "proxies:\n" + selected + "  - name: profile-egress\n    type: socks5\n"
            f"    server: {host}\n    port: {port}\n    udp: true\n"
            f"    username: {json.dumps(user)}\n    password: {json.dumps(password)}\n" + dialer +
            "tun:\n  enable: true\n  device: tun0\n  file-descriptor: 3\n"
            "  stack: gvisor\n  mtu: 1500\n  inet4-address: [198.18.0.1/15]\n"
            "  auto-route: false\n  auto-detect-interface: false\n"
            "rules:\n" + rule + "  - MATCH,profile-egress\n")


def intermediate_proxy(env):
    """Read the launcher's private, importer-sanitized selected-node file, if configured."""
    path = env.get('MIHOMO_PROXY_CONFIG')
    if not path:
        return None
    try:
        path = Path(path)
        # With DAC_OVERRIDE dropped, only the host file owner can read the 0600 bind mount.
        uid = os.geteuid()
        os.seteuid(path.stat().st_uid)
        try:
            document = json.loads(path.read_text())
        finally:
            os.seteuid(uid)
        nodes = document['proxies']
        if set(document) != {'proxies'} or not isinstance(nodes, list) or len(nodes) > 1:
            raise ValueError
        if not nodes:
            return None
        node = nodes[0]
        if (not isinstance(node, dict) or not isinstance(node.get('name'), str) or
                not isinstance(node.get('type'), str) or not isinstance(node.get('server'), str) or
                not isinstance(node.get('port'), int) or isinstance(node.get('port'), bool) or
                not 1 <= node['port'] <= 65535):
            raise ValueError
        node['server'] = str(ipaddress.IPv4Address(node['server']))
        return node
    except (OSError, ValueError, KeyError, TypeError):
        raise ValueError('invalid selected intermediate proxy configuration') from None


def _csv(raw):
    """Items of a comma-separated setting; blanks around items are dropped, empty items are kept so they fail."""
    raw = (raw or '').strip()
    return [part.strip() for part in raw.split(',')] if raw else []


def host_ports(env, key='HOST_PORTS'):
    """TCP ports of the docker-bridge host address that the profile may reach (default: none)."""
    ports = []
    for item in _csv(env.get(key)):
        if not (item.isascii() and item.isdigit() and 1 <= int(item) <= 65535):
            raise ValueError(f'{key} must list TCP ports 1..65535')
        if int(item) not in ports:
            ports.append(int(item))
    return ports


DOMAIN_LABEL = r'[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?'
DOMAIN_RE = re.compile(rf'{DOMAIN_LABEL}(\.{DOMAIN_LABEL})*')


def blocked_domains(env):
    """Domains (and their subdomains) the resolver must refuse; ASCII hostnames only, so the value can
    never inject resolver configuration."""
    domains = []
    for item in _csv(env.get('BLOCKED_DOMAINS')):
        domain = item.lower().removesuffix('.')
        if not (len(domain) <= 253 and DOMAIN_RE.fullmatch(domain)):
            raise ValueError('BLOCKED_DOMAINS must list ASCII domain names')
        if domain not in domains:
            domains.append(domain)
    return domains


def unbound_refusals(domains):
    return ''.join(f'local-zone: "{domain}." always_refuse\n' for domain in domains)


def check_route():
    host, port, proxy = config(os.environ)
    user, password = (part.encode() for part in _parse(proxy)[2:])
    chained = intermediate_proxy(os.environ) is not None
    if chained:
        log = open('/run/mihomo-check.log', 'rb')
    os.setgroups([])
    os.setgid(65532)
    os.setuid(65532)
    print('Configuration: ok', flush=True)
    stage = 'Intermediate' if chained else 'SOCKS5'
    try:
        if chained:
            for attempt in range(50):
                try:
                    conn = socket.create_connection(('127.0.0.1', 7891), timeout=8)
                    break
                except ConnectionRefusedError:
                    if attempt == 49:
                        raise
                    time.sleep(0.1)
        else:
            conn = socket.create_connection((host, port), timeout=5)
        with conn, conn.makefile('rb') as reply:
            if chained:
                conn.sendall(b'\x05\x01\x00')
                if reply.read(2) != b'\x05\x00':
                    raise ConnectionError
                conn.sendall(b'\x05\x01\x00\x01' + socket.inet_aton(host) + port.to_bytes(2, 'big'))
                if reply.read(4) != b'\x05\x00\x00\x01' or len(reply.read(6)) != 6:
                    raise ConnectionError
            conn.sendall(b'\x05\x01\x02')
            try:
                method = reply.read(2)
            finally:
                # Mihomo accepts CONNECT optimistically. Confirm the outbound dial even for a silent exit.
                if chained and b'match InPort(7891) using selected-intermediate' in log.read():
                    print('Intermediate: ok', flush=True)
                    stage = 'SOCKS5'
            if stage != 'SOCKS5' or method != b'\x05\x02':
                raise ConnectionError
            conn.sendall(b'\x01' + bytes([len(user)]) + user + bytes([len(password)]) + password)
            if reply.read(2) != b'\x01\x00':
                raise ConnectionError
    except OSError:
        print(f'{stage}: failed')
        raise SystemExit(1) from None
    print('SOCKS5: ok')


def main():
    try:
        host, port, proxy = config(os.environ)
    except ProxyNotResolved as error:
        raise SystemExit(str(error)) from None
    except (KeyError, ValueError, TypeError):
        raise SystemExit('Invalid SOCKS5 configuration (IPv4, port, nonempty credentials required)') from None
    try:
        ports = host_ports(os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    Path('/run/host-ports').write_text(', '.join(map(str, ports)))
    try:
        domains = blocked_domains(os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    Path('/run/blocked-domains.conf').write_text('server:\n' + unbound_refusals(domains) if domains else '')
    try:
        intermediate = intermediate_proxy(os.environ)
    except ValueError as error:
        raise SystemExit(str(error)) from None
    address, target_port, protocol = host, port, 'tcp'
    if intermediate:
        address, target_port = intermediate['server'], intermediate['port']
        if intermediate['type'] in ('hysteria2', 'hysteria', 'tuic', 'wireguard'):
            protocol = 'udp'
    Path('/run/proxy-address').write_text(f'{address} {target_port} {protocol}\n')
    path = Path('/run/mihomo.yaml')
    path.unlink(missing_ok=True)
    with path.open('x') as stream:
        route = mihomo_config(host, port, *_parse(proxy)[2:], intermediate, os.environ.get("AI_BOX_CHECK") == "1")
        stream.write(route)
    path.chmod(0o600)
    os.chown(path, 65532, 65532)


if __name__ == '__main__':
    if sys.argv[1:] == ['--check']:
        check_route()
    else:
        main()
