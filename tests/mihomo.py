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
network, proxy, gateway, intermediate, chained_gateway = (
    f'ai-box-mihomo-{suffix}-{name}' for name in ('net', 'proxy', 'gateway', 'intermediate', 'chained'))


def docker(*args, **kwargs):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True, **kwargs)


def gateway_exec(*args, check=True):
    return subprocess.run(['docker', 'exec', gateway, *args], check=check, capture_output=True, text=True)


def chained_exec(*args, check=True):
    return subprocess.run(['docker', 'exec', chained_gateway, *args], check=check, capture_output=True, text=True)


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
    docker('start', proxy)
    time.sleep(0.5)
    docker('run', '-d', '--name', intermediate, '--network', network, '-v',
           f'{ROOT}/tests/mock_socks5_forward.py:/test:ro', '--entrypoint', 'python3', image, '-u', '/test')
    intermediate_ip = json.loads(docker('inspect', intermediate).stdout)[0]['NetworkSettings']['Networks'][network]['IPAddress']
    with tempfile.TemporaryDirectory(prefix='ai-box-proxy-chain-') as directory:
        profile_proxies = Path(directory) / 'proxies.json'
        profile_proxies.write_text(json.dumps({'proxies': [{'name': 'shared-hop', 'type': 'socks5',
            'server': intermediate_ip, 'port': 1080}]}))
        docker('run', '-d', '--name', chained_gateway, '--network', network,
               '-v', f'{profile_proxies}:/run/profile-proxies.json:ro',
               '-e', f'MIHOMO_PROXY_CONFIG=/run/profile-proxies.json', *env, *caps,
               '--device-cgroup-rule', 'c 10:200 rwm', '--security-opt', 'no-new-privileges', '--read-only',
               '--tmpfs', '/run', '--tmpfs', '/tmp', '--sysctl', 'net.ipv6.conf.all.disable_ipv6=1',
               '--sysctl', 'net.ipv6.conf.default.disable_ipv6=1', '--sysctl', 'net.ipv4.ip_unprivileged_port_start=1024',
               image)
        wait_for_mihomo(chained_gateway)
        chain_capture = subprocess.Popen(['docker', 'exec', chained_gateway, 'timeout', '6', 'tcpdump', '-p', '-n', '-l', '-i',
                                          'eth0', 'ip and (tcp or udp) and not host ' + proxy_ip + ' and not host ' + intermediate_ip],
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        time.sleep(0.5)
        response = chained_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '8',
                                'http://203.0.113.9/', check=False)
        assert response.returncode == 0 and response.stdout == 'via-mihomo', response.stderr
        intermediate_logs = docker('logs', intermediate).stdout
        assert f'CONNECT {proxy_ip} 1080' in intermediate_logs, intermediate_logs
        chain_capture_output, _ = chain_capture.communicate(timeout=8)
        assert not chain_capture_output.strip(), f'chain sent packets to an unapproved eth0 destination: {chain_capture_output}'
        docker('stop', intermediate)
        failed_capture = subprocess.Popen(['docker', 'exec', chained_gateway, 'timeout', '6', 'tcpdump', '-p', '-n', '-l', '-i',
                                           'eth0', 'ip and (tcp or udp) and not host ' + intermediate_ip],
                                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        time.sleep(0.5)
        failed_hop = chained_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '3',
                                  'http://198.51.100.9/', check=False)
        failed_dns = chained_exec('dig', '+time=1', '+tries=1', '@127.0.0.1', f'{uuid.uuid4().hex}.example.com', check=False)
        failed_capture_output, _ = failed_capture.communicate(timeout=8)
        assert failed_hop.returncode != 0, 'traffic bypassed a failed intermediate proxy'
        assert 'status: NOERROR' not in failed_dns.stdout, f'DNS succeeded after the intermediate proxy stopped: {failed_dns.stdout}'
        assert not failed_capture_output.strip(), f'traffic escaped after intermediate failure ({proxy_ip=} {intermediate_ip=}): {failed_capture_output[:500]}'
        docker('start', intermediate)
        time.sleep(0.5)
        docker('stop', proxy)
        failed_exit = chained_exec('curl', '--noproxy', '*', '--silent', '--fail', '--max-time', '3',
                                   'http://198.51.100.9/', check=False)
        failed_exit_dns = chained_exec('dig', '+time=1', '+tries=1', '@127.0.0.1', f'{uuid.uuid4().hex}.example.com', check=False)
        assert failed_exit.returncode != 0, 'traffic bypassed a failed profile SOCKS5 exit'
        assert 'status: NOERROR' not in failed_exit_dns.stdout, 'DNS succeeded after the profile SOCKS5 exit stopped'
    print('PASS: direct and chained routes work; either selected hop failing blocks the route')
finally:
    for name in (chained_gateway, intermediate, gateway, proxy):
        subprocess.run(['docker', 'rm', '-f', name], capture_output=True)
    subprocess.run(['docker', 'network', 'rm', network], capture_output=True)
