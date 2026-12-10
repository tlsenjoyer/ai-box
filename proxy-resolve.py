#!/usr/bin/env python3
"""Host-side proxy name resolution; the gateway never resolves names itself.

Usage: proxy-resolve.py ENV_FILE [CURRENT_IP] < compose-config.json
Prints the IPv4 address the gateway must be pinned to.
"""
import importlib.util
import ipaddress
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlencode

STALE = ('SOCKS5_BOOTSTRAP_IP', 'SOCKS5_RESOLVED_IP')
HINT = 'put the IP address directly in the SOCKS5_PROXY URI instead'


def stale_settings(env_file):
    """Names of manual proxy-address settings that have a value in the env file."""
    found = []
    for line in Path(env_file).read_text().splitlines():
        match = re.match(r'\s*(?:export\s+)?(' + '|'.join(STALE) + r')\s*=\s*(.*)', line)
        # An unquoted value ends at a ' #' comment, as in Compose env files.
        if match and re.split(r'(?:^|\s)#', match.group(2).strip(), maxsplit=1)[0].strip().strip('\'"'):
            found.append(match.group(1))
    return found


def lookup(hostname):
    result = subprocess.run(
        ['curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '15',
         '--max-filesize', '65536', '-H', 'accept: application/dns-json',
         'https://1.1.1.1/dns-query?' + urlencode({'name': hostname, 'type': 'A'})],
        capture_output=True, check=True, timeout=20)
    addresses = set()
    for answer in json.loads(result.stdout).get('Answer', []):
        if answer['type'] == 1:
            addresses.add(ipaddress.IPv4Address(answer['data']))
    if not addresses:
        raise ValueError('proxy has no IPv4 address')
    return addresses


def choose(addresses, current):
    """Keep the running address while DNS still lists it, else the lowest one."""
    if current:
        try:
            if ipaddress.IPv4Address(current) in addresses:
                return ipaddress.IPv4Address(current)
        except ipaddress.AddressValueError:
            pass
    return min(addresses)


def main(argv):
    env_file, current = argv[1], (argv[2] if len(argv) > 2 else '')
    stale = stale_settings(env_file)
    if stale:
        raise SystemExit(f'{", ".join(stale)} is no longer supported: {HINT}')
    spec = importlib.util.spec_from_file_location('gateway_config', Path(__file__).with_name('gateway-config.py'))
    gateway = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gateway)
    try:
        env = json.load(sys.stdin)['services']['vpn-gateway']['environment']
        hostname = gateway.proxy_hostname(env)
        if hostname is None:
            print(gateway.config(env)[0])
            return
        address = choose(lookup(hostname), current)
        gateway.config({**env, 'SOCKS5_RESOLVED_IP': str(address)})
        print(address)
    except (KeyError, ValueError, TypeError, subprocess.SubprocessError):
        raise SystemExit('Invalid SOCKS5 configuration or proxy DNS lookup failed') from None


if __name__ == '__main__':
    main(sys.argv)
