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
        if path.is_file() and path.name != '.git':
            shutil.copy(path, root)
    compose = root / 'docker-compose.yml'
    compose.write_text(compose.read_text().replace('ai-box-vpn-gateway', image))
    env = dict(os.environ, XDG_CONFIG_HOME=directory, XDG_STATE_HOME=str(root / "state"))
    profiles = root / 'config' / 'ai-box' / 'profiles'
    env['XDG_CONFIG_HOME'] = str(root / 'config')
    profiles.mkdir(parents=True)
    profile = profiles / 'work.env'

    def check(*expected):
        result = subprocess.run([root / 'ai-box', '--check', 'work'], cwd=root, env=env,
                                text=True, capture_output=True, timeout=60)
        assert result.stdout.splitlines() == [f'{stage}: {status}' for stage, status in zip(
            ('Configuration', 'Intermediate', 'SOCKS5', 'DNS', 'Country'), expected, strict=True)], result
        assert bool(result.returncode) == ('failed' in expected), result

    docker('build', '-q', '-t', image, '-f', str(root / 'Dockerfile.gateway'), directory)
    docker('network', 'create', '--label', 'com.docker.compose.network=default',
           '--label', f'com.docker.compose.project={project}', network)
    try:
        proxy = docker('run', '-d', '--network', network, '--name', project, '--entrypoint', 'python3',
                       image, '-c', 'import socket,time; s=socket.socket(); s.bind(("",1080)); s.listen(); '
                       'client,_=s.accept(); print("accepted",flush=True); time.sleep(60)')
        ip = docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', proxy)
        profile.write_text(f'AGENT=claude\nPROJECTS_DIR=/tmp\nCOMPOSE_PROJECT={project}\n'
                           f'SOCKS5_PROXY=socks5://test:test@{ip}:1080\n')
        check('ok', 'skipped', 'failed', 'skipped', 'skipped')
        assert docker('logs', proxy) == 'accepted'
        docker('rm', '-f', project)
        proxy = docker('run', '-d', '--network', network, '--name', project,
                       '-v', f'{ROOT}/tests/mock_socks5.py:/test:ro', '--entrypoint', 'python3', image, '-u', '/test')
        ip = docker('inspect', '--format', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', proxy)
        profile.write_text(f'AGENT=claude\nPROJECTS_DIR=/tmp\nCOMPOSE_PROJECT={project}\n'
                           f'SOCKS5_PROXY=socks5://test:test@{ip}:1080\nBLOCKED_DOMAINS=api.anthropic.com\n')
        check('ok', 'skipped', 'ok', 'failed', 'skipped')
    finally:
        subprocess.run(['docker', 'rm', '-f', project], capture_output=True)
        docker('network', 'rm', network)
        docker('image', 'rm', image)
