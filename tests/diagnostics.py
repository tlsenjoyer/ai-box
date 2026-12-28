#!/usr/bin/env python3
"""Exercise --check in a disposable Compose project with controlled proxies."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[1]
project = 'ai-box-check-' + uuid.uuid4().hex[:8]
image = project + '-gateway'
network = project + '_default'


def docker(*args):
    return subprocess.check_output(['docker', *args], text=True).strip()


with tempfile.TemporaryDirectory() as directory:
    root = Path(directory)
    for path in ROOT.iterdir():
        if path.name in ('ai-box', '.dockerignore', 'Dockerfile.gateway', 'docker-compose.yml', 'unbound.conf',
                         'resolv.conf', 'entrypoint.sh', 'ensure-locale.sh') or path.suffix == '.py':
            shutil.copy(path, root)
    compose = root / 'docker-compose.yml'
    compose.write_text(compose.read_text().replace('ai-box-vpn-gateway', image))
    env = dict(os.environ, XDG_STATE_HOME=str(root / 'state'))
    profiles = root / 'config' / 'ai-box' / 'profiles'
    env['XDG_CONFIG_HOME'] = str(root / 'config')
    profiles.mkdir(parents=True)
    profile = profiles / 'work.env'

    def check(*expected):
        original = profile.read_bytes()
        result = subprocess.run([root / 'ai-box', '--check', 'work'], cwd=root, env=env,
                                text=True, capture_output=True, timeout=60)
        assert result.stdout.splitlines() == [f'{stage}: {status}' for stage, status in zip(
            ('Configuration', 'Intermediate', 'SOCKS5', 'DNS', 'Country', 'Timezone'), expected, strict=True)], result
        assert original == profile.read_bytes()
        if expected[-1] == 'failed':
            assert 'detected=Europe/Amsterdam country=NL' in result.stderr, result
        assert bool(result.returncode) == ('failed' in expected), result

    docker('build', '-q', '-t', image, '-f', str(root / 'Dockerfile.gateway'), directory)
    docker('network', 'create', '--label', 'com.docker.compose.network=default',
           '--label', f'com.docker.compose.project={project}', network)
    try:
        silent = docker('run', '-d', '--network', network, '--name', project + '-silent', '--entrypoint', 'python3',
                       image, '-c', 'import socket,time; s=socket.socket(); s.bind(("",1080)); s.listen(); '
                       'first,_=s.accept(); print("accepted",flush=True); second,_=s.accept(); time.sleep(60)')
        silent_ip = docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', silent)
        profile.write_text(f'AGENT=claude\nMOUNTS=\nCOMPOSE_PROJECT={project}\n'
                           f'SOCKS5_PROXY=socks5://test:test@{silent_ip}:1080\n')
        check('ok', 'skipped', 'failed', 'skipped', 'skipped', 'skipped')
        assert docker('logs', silent) == 'accepted'
        proxy = docker('run', '-d', '--network', network, '--name', project,
                       '-v', f'{ROOT}/tests/mock_socks5.py:/test:ro', '--entrypoint', 'python3', image, '-u', '/test')
        ip = docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', proxy)
        profile.write_text(f'AGENT=claude\nMOUNTS=\nCOMPOSE_PROJECT={project}\n'
                           f'SOCKS5_PROXY=socks5://test:test@{ip}:1080\nBLOCKED_DOMAINS=api.anthropic.com\n')
        check('ok', 'skipped', 'ok', 'failed', 'skipped', 'skipped')
        unbound = root / 'unbound.conf'
        unbound.write_text(unbound.read_text().replace('server:', 'server:\n    local-data: "api.anthropic.com. A 192.0.2.1"'))
        profile.write_text(profile.read_text().split('BLOCKED_DOMAINS')[0])
        compose.write_text(compose.read_text().replace('    volumes:',
            f'    volumes:\n      - {ROOT}/tests/mock_geoip.sh:/usr/local/bin/curl:ro', 1))
        check('ok', 'skipped', 'ok', 'ok', 'skipped', 'failed')
        profile.write_text(profile.read_text() + 'TZ=Europe/Berlin\n')
        check('ok', 'skipped', 'ok', 'ok', 'skipped', 'failed')
        profile.write_text(profile.read_text().replace('Europe/Berlin', 'Europe/Amsterdam'))
        check('ok', 'skipped', 'ok', 'ok', 'skipped', 'ok')
        profile.write_text(profile.read_text() + 'EXPECTED_EXIT_COUNTRY=US\n')
        check('ok', 'skipped', 'ok', 'ok', 'failed', 'skipped')
        relay_config = root / 'relay.yaml'
        relay_config.write_text('mixed-port: 1080\nallow-lan: true\nauthentication: [relay:relay-pass]\nmode: direct\n')
        relay = docker('run', '-d', '--network', network, '--name', project + '-relay',
                       '-v', f'{relay_config}:/relay.yaml:ro', '--entrypoint', 'mihomo', image, '-f', '/relay.yaml')
        hop = docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', relay)
        node = root / 'node.yaml'
        node.write_text(f'proxies:\n  - {{name: relay, type: socks5, username: relay, password: relay-pass, server: {hop}, port: 1080}}\n')
        subprocess.run([root / 'ai-box', '--add-proxy', node], env=env, check=True)
        subprocess.run([root / 'ai-box', '--set-proxy', 'work', 'manual', 'relay'], env=env, check=True)
        profile.write_text(profile.read_text().replace('COUNTRY=US', 'COUNTRY=NL'))
        check('ok', 'ok', 'ok', 'ok', 'ok', 'ok')
        assert f'accepted {hop}' in docker('logs', proxy)
        profile.write_text(profile.read_text().replace('test:test', 'test:invalid'))
        check('ok', 'ok', 'failed', 'skipped', 'skipped', 'skipped')
        profile.write_text(profile.read_text().replace(ip + ':1080', silent_ip + ':1080'))
        check('ok', 'ok', 'failed', 'skipped', 'skipped', 'skipped')
        node.write_text(node.read_text().replace('relay-pass', 'bad-pass').replace('name: relay', 'name: bad'))
        subprocess.run([root / 'ai-box', '--add-proxy', node], env=env, check=True)
        subprocess.run([root / 'ai-box', '--set-proxy', 'work', 'manual', 'bad'], env=env, check=True)
        check('ok', 'failed', 'skipped', 'skipped', 'skipped', 'skipped')
        docker('stop', '-t', '1', relay)
        check('ok', 'failed', 'skipped', 'skipped', 'skipped', 'skipped')
    finally:
        subprocess.run(['docker', 'rm', '-f', project + '-relay', project + '-silent'], capture_output=True)
        subprocess.run(['docker', 'rm', '-f', project], capture_output=True)
        docker('network', 'rm', network)
        docker('image', 'rm', '--no-prune', image)
