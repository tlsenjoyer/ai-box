#!/usr/bin/env python3
"""Exercise an authenticated SOCKS5 route and fail-closed behavior in real Docker gateways."""
import json
import subprocess
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
suffix = uuid.uuid4().hex[:8]
network, proxy, gateway = (f'ai-box-mihomo-{suffix}-{name}' for name in ('net', 'proxy', 'gateway'))


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, **kwargs)


def gateway_exec(*args, check=True):
    return subprocess.run(['docker', 'exec', gateway, *args], check=check, capture_output=True, text=True)


try:
    docker('network', 'create', network)
    image = docker('image', 'inspect', 'ai-box-vpn-gateway', '--format', '{{.Id}}').stdout.strip()
    docker('run', '-d', '--name', proxy, '--network', network, '-v', f'{ROOT}/tests/mock_socks5.py:/test:ro',
           '--entrypoint', 'python3', image, '-u', '/test')
    proxy_ip = json.loads(docker('inspect', proxy).stdout)[0]['NetworkSettings']['Networks'][network]['IPAddress']
    env = [
        '-e', f'SOCKS5_HOST={proxy_ip}', '-e', 'SOCKS5_PORT=1080', '-e', 'SOCKS5_USER=test', '-e',
        'SOCKS5_PASS=test', '-e', 'EXPECTED_EXIT_COUNTRY=', '-e', 'LANG=en_US.UTF-8', '-e', 'LC_ALL=en_US.UTF-8',
    ]
    caps = ['--cap-drop', 'ALL']
    for cap in ('NET_ADMIN', 'MKNOD', 'SETUID', 'SETGID', 'SETPCAP', 'CHOWN', 'NET_BIND_SERVICE', 'KILL', 'NET_RAW'):
        caps += ['--cap-add', cap]
    docker('run', '-d', '--name', gateway, '--network', network, *env, *caps,
           '--device-cgroup-rule', 'c 10:200 rwm', '--security-opt', 'no-new-privileges', '--read-only',
           '--tmpfs', '/run', '--tmpfs', '/tmp', '--sysctl', 'net.ipv6.conf.all.disable_ipv6=1',
           '--sysctl', 'net.ipv6.conf.default.disable_ipv6=1', '--sysctl', 'net.ipv4.ip_unprivileged_port_start=1024',
           image)
    for _ in range(100):
        state = json.loads(docker('inspect', gateway).stdout)[0]['State']
        if not state['Running']:
            raise RuntimeError('gateway exited before starting Mihomo')
        result = gateway_exec('sh', '-c', 'test -s /run/mihomo.pid && kill -0 "$(cat /run/mihomo.pid)"', check=False)
        if result.returncode == 0:
            break
        time.sleep(0.1)
    else:
        raise RuntimeError('gateway did not start Mihomo')
    time.sleep(1)
    pid = gateway_exec('cat', '/run/mihomo.pid').stdout.strip()
    assert gateway_exec('ps', '-o', 'comm=', '-p', pid).stdout.strip() == 'mihomo'
    assert gateway_exec('ps', '-o', 'uid=', '-p', pid).stdout.strip() == '65532'
    assert gateway_exec('sh', '-c', f"awk '/^CapEff:/ {{print $2}}' /proc/{pid}/status").stdout.strip() == '0000000000000000'
    response = gateway_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '8', 'http://203.0.113.9/', check=False)
    if response.returncode:
        print(gateway_exec('ps', '-o', 'pid,uid,stat,args', check=False).stdout)
        print(gateway_exec('ip', '-s', 'link', 'show', 'tun0', check=False).stdout)
        print(gateway_exec('nft', 'list', 'set', 'inet', 'ai_guard', 'country_allowed', check=False).stdout)
        print('SOCKS endpoint logs', docker('logs', proxy).stdout)
        raise RuntimeError(f'authenticated SOCKS route failed with curl status {response.returncode}')
    assert response.stdout == 'via-mihomo', response.stdout
    docker('stop', proxy)
    capture = subprocess.Popen(['docker', 'exec', gateway, 'timeout', '6', 'tcpdump', '-p', '-n', '-l', '-i',
                                'eth0', f'ip and (tcp or udp) and not host {proxy_ip}'], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True)
    time.sleep(0.5)
    direct = gateway_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '3',
                          'http://198.51.100.9/', check=False)
    dns = gateway_exec('dig', '+time=1', '+tries=1', '@127.0.0.1', 'example.com', check=False)
    capture_output, _ = capture.communicate(timeout=8)
    assert direct.returncode != 0, 'traffic succeeded after the SOCKS5 proxy stopped'
    assert dns.returncode != 0, 'DNS succeeded after the SOCKS5 proxy stopped'
    assert not capture_output.strip(), f'direct packet escaped via eth0: {capture_output}'
    print('PASS: authenticated SOCKS5 carries gateway traffic; proxy failure blocks traffic and DNS without eth0 leaks')
finally:
    for name in (gateway, proxy):
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    subprocess.run(['docker', 'network', 'rm', network], capture_output=True)
