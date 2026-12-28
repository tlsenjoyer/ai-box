#!/usr/bin/env python3
"""Refresh the same named relay during a real gateway session, then launch offline."""
import http.server
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import uuid

import yaml
from proxies import Handler, ROOT

network = 'refresh-' + uuid.uuid4().hex[:8]
image = 'ai-box-vpn-gateway'


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


def proxy(name, config, entrypoint, flag):
    container = network + '-' + name
    docker('run', '-d', '--name', container, '--network', network, '-v', f'{config}:/test:ro',
           '--entrypoint', entrypoint, image, flag, '/test')
    return docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', container)


def offer(ip):
    Handler.body = f'proxies:\n  - {{name: relay, type: socks5, server: {ip}, port: 1080}}\n'.encode()


def test(directory):
    env = dict(os.environ, XDG_CONFIG_HOME=str(directory / 'config'), XDG_STATE_HOME=str(directory / 'state'))
    cli = directory / 'ai-box'

    def box(*args, success=True):
        result = subprocess.run([cli, *args], env=env, cwd=directory, capture_output=True, text=True, timeout=30)
        assert 'private-token' not in result.stdout + result.stderr
        assert (result.returncode == 0) == success, result.stderr
        return result.stdout

    for source in [ROOT / 'ai-box', ROOT / 'resolv.conf', *ROOT.glob('*.py')]:
        shutil.copy(source, directory)
    # Keep the real gateway. The test exit only serves HTTP, so probe readiness locally.
    compose = yaml.safe_load((ROOT / 'docker-compose.yml').read_text())
    gateway = compose['services']['vpn-gateway']
    del gateway['build']
    gateway['stop_grace_period'] = '1s'
    gateway['volumes'].append(f'{ROOT}/tests/mock_geoip.sh:/usr/local/bin/curl:ro')
    gateway['healthcheck'] = {'test': ['CMD-SHELL', 'nft get element inet ai_guard country_allowed { tcp }'],
                              'interval': '1s'}
    compose['networks'] = {'default': {'external': True, 'name': network}}
    compose['services']['agent'] = {
        'image': image, 'network_mode': 'service:vpn-gateway', 'volumes': [f'{directory}:/session'],
        'entrypoint': ['sh', '-ec', '''
            fetch() { curl --fail --silent --show-error --max-time 6 http://203.0.113.9/; }
            fetch
            if ! test -f /session/updated; then
                touch /session/ready
                until test -f /session/updated; do sleep 0.1; done
                fetch
            fi
        '''],
    }
    (directory / 'docker-compose.yml').write_text(yaml.safe_dump(compose))
    exit_ip = proxy('exit', ROOT / 'tests/mock_socks5.py', 'python3', '-u')
    relay = directory / 'relay.yaml'
    relay.write_text('mixed-port: 1080\nallow-lan: true\nmode: direct\n')
    old = proxy('old', relay, 'mihomo', '-f')
    new = proxy('new', relay, 'mihomo', '-f')
    profiles = directory / 'config' / 'ai-box' / 'profiles'
    profiles.mkdir(parents=True)
    (profiles / 'work.env').write_text(f'AGENT=claude\nTZ=Europe/Amsterdam\nMOUNTS=\nCOMPOSE_PROJECT={network}\n'
                                       f'SOCKS5_PROXY=socks5://test:test@{exit_ip}:1080\n')
    with http.server.HTTPServer(('127.0.0.1', 0), Handler) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        offer(old)
        box('--import-subscription', 'feed', f'http://127.0.0.1:{server.server_port}/private-token')
        box('--set-proxy', 'work', 'feed', 'relay')
        with subprocess.Popen([cli, 'work'], env=env, cwd=directory, stdout=subprocess.PIPE, text=True) as session:
            try:
                for _ in range(200):
                    if (directory / 'ready').exists():
                        break
                    assert session.poll() is None, 'session exited before refresh'
                    time.sleep(.1)
                else:
                    raise TimeoutError('no traffic through original relay')
                offer(new)
                box('--update-subscription', 'feed')
            finally:
                (directory / 'updated').touch()
                try:
                    output, _ = session.communicate(timeout=15)
                except subprocess.TimeoutExpired:
                    session.terminate()
                    raise
            assert session.returncode == 0 and output.count('via-mihomo') == 2, output
        server.shutdown()
    assert len(Handler.user_agents) == 2
    logs = docker('logs', network + '-exit')
    assert logs.count(f'accepted {old}') == 2 and f'accepted {new}' not in logs, logs
    box('--down', 'work')
    box('--update-subscription', 'feed', success=False)
    assert 'via-mihomo' in box('work')
    assert f'accepted {new}' in docker('logs', network + '-exit')


network_id = docker('network', 'create', network)
try:
    with tempfile.TemporaryDirectory() as tmp:
        test(Path(tmp))
    print('PASS: active session kept the original relay and offline restart picked up the refresh')
finally:
    ids = docker('ps', '-aq', '--filter', f'network={network_id}').split()
    if ids:
        docker('rm', '-f', *ids)
    docker('network', 'rm', network)
