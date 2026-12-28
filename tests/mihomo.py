#!/usr/bin/env python3
"""Exercise an authenticated SOCKS5 route and fail-closed behavior in real Docker gateways."""
import json
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
suffix = uuid.uuid4().hex[:8]
network, proxy, gateway, intermediate, chained_gateway, other_exit, other_gateway, http_gateway = (
    f'ai-box-mihomo-{suffix}-{name}' for name in
    ('net', 'proxy', 'gateway', 'intermediate', 'chained', 'second-exit', 'second-chain', 'http'))


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, **kwargs)


def address(name):
    return json.loads(docker('inspect', name).stdout)[0]['NetworkSettings']['Networks'][network]['IPAddress']


def gateway_exec(*args, check=True, container=gateway):
    return subprocess.run(['docker', 'exec', container, *args], check=check, capture_output=True, text=True)


def start_gateway(name, exit_ip, *options):
    docker('run', '-d', '--name', name, '--network', network, '-e', f'SOCKS5_HOST={exit_ip}', *env, *caps,
           '--device-cgroup-rule', 'c 10:200 rwm', '--security-opt', 'no-new-privileges', '--read-only',
           '--tmpfs', '/run', '--tmpfs', '/tmp', '--sysctl', 'net.ipv6.conf.all.disable_ipv6=1',
           '--sysctl', 'net.ipv6.conf.default.disable_ipv6=1', '--sysctl', 'net.ipv4.ip_unprivileged_port_start=1024',
           *options, image)
    wait_for_mihomo(name)
    for _ in range(50):
        if not gateway_exec('nft', 'get', 'element', 'inet', 'ai_guard', 'country_allowed', '{ tcp }',
                            container=name, check=False).returncode:
            return
        time.sleep(0.1)
    raise RuntimeError('gateway lease did not open')


def verify_failure(container, first_hop):
    capture = subprocess.Popen(['docker', 'exec', container, 'timeout', '6', 'tcpdump', '-Q', 'out', '-p', '-n', '-l', '-i',
                                'eth0', f'ip and (tcp or udp) and not host {first_hop}'], stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)
    request = gateway_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '3',
                           'http://203.0.113.9/', check=False, container=container)
    dns = gateway_exec('dig', '+time=1', '+tries=1', '@127.0.0.1', f'{uuid.uuid4().hex}.example.com',
                       check=False, container=container)
    packets, errors = capture.communicate(timeout=8)
    assert capture.returncode == 124 and 'listening on eth0' in errors, errors
    assert request.returncode != 0, 'traffic succeeded despite a failed proxy'
    assert 'status: NOERROR' not in dns.stdout, 'DNS succeeded despite a failed proxy'
    assert not packets.strip(), f'direct packet escaped via eth0: {packets[:500]}'


def wait_for_mihomo(container):
    for _ in range(100):
        state = json.loads(docker('inspect', container).stdout)[0]['State']
        if not state['Running']:
            raise RuntimeError(f'{container} exited before starting Mihomo')
        result = subprocess.run(['docker', 'exec', container, 'sh', '-c',
                                 'test -s /run/mihomo.pid && kill -0 "$(cat /run/mihomo.pid)"'],
                                capture_output=True)
        if result.returncode == 0:
            return
        time.sleep(0.1)
    raise RuntimeError(f'{container} did not start Mihomo')


try:
    docker('network', 'create', network)
    image = docker('image', 'inspect', 'ai-box-vpn-gateway', '--format', '{{.Id}}').stdout.strip()
    for endpoint in (proxy, other_exit):
        docker('run', '-d', '--name', endpoint, '--network', network, '-v', f'{ROOT}/tests/mock_socks5.py:/test:ro',
               '--entrypoint', 'python3', image, '-u', '/test')
    proxy_ip = address(proxy)
    env = [
        '-v', f'{ROOT}/tests/mock_geoip.sh:/usr/local/bin/curl:ro', '-e', 'EXPECTED_TZ=Europe/Amsterdam',
        '-e', 'SOCKS5_PORT=1080', '-e', 'SOCKS5_USER=test', '-e',
        'SOCKS5_PASS=test', '-e', 'EXPECTED_EXIT_COUNTRY=', '-e', 'LANG=en_US.UTF-8', '-e', 'LC_ALL=en_US.UTF-8',
    ]
    caps = ['--cap-drop', 'ALL']
    for cap in ('NET_ADMIN', 'MKNOD', 'SETUID', 'SETGID', 'SETPCAP', 'CHOWN', 'NET_BIND_SERVICE', 'KILL', 'NET_RAW'):
        caps += ['--cap-add', cap]
    start_gateway(gateway, proxy_ip)
    route = gateway_exec('ip', '-j', 'route', 'get', proxy_ip).stdout
    assert 'gateway' not in json.loads(route)[0], route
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
    docker('stop', '-t', '1', proxy)
    verify_failure(gateway, proxy_ip)
    docker('start', proxy)
    with tempfile.TemporaryDirectory(prefix='ai-box-proxy-chain-') as directory:
        relay = Path(directory) / 'relay.yaml'
        relay.write_text('mixed-port: 1080\nallow-lan: true\nmode: direct\n')
        docker('run', '-d', '--name', intermediate, '--network', network, '-v', f'{relay}:/relay.yaml:ro',
               '--entrypoint', 'mihomo', image, '-f', '/relay.yaml')
        intermediate_ip = address(intermediate)
        for name, endpoint, kind in ((chained_gateway, proxy, 'socks5'), (other_gateway, other_exit, 'socks5'),
                                     (http_gateway, proxy, 'http')):
            config = Path(directory) / f'{kind}.json'
            config.write_text(json.dumps({'proxies': [{'name': 'shared-hop', 'type': kind,
                                                      'server': intermediate_ip, 'port': 1080}]}))
            config.chmod(0o600)
            start_gateway(name, address(endpoint), '-v', f'{config}:/run/profile-proxies.json:ro',
                          '-e', 'MIHOMO_PROXY_CONFIG=/run/profile-proxies.json')
            before = docker('logs', endpoint).stdout
            response = gateway_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '8',
                                    'http://203.0.113.9/', container=name)
            assert response.stdout == 'via-mihomo'
            logs = docker('logs', endpoint).stdout[len(before):]
            assert f'accepted {intermediate_ip}' in logs, logs
        docker('stop', '-t', '1', intermediate)
        verify_failure(chained_gateway, intermediate_ip)
        docker('start', intermediate)
        docker('stop', '-t', '1', proxy)
        verify_failure(chained_gateway, intermediate_ip)
    print('PASS: direct, shared SOCKS5 and HTTP routes, distinct exits, fail-closed HTTP and DNS')
finally:
    for name in (http_gateway, other_gateway, other_exit, chained_gateway, intermediate, gateway, proxy):
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    subprocess.run(['docker', 'network', 'rm', network], capture_output=True)
