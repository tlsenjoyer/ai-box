#!/usr/bin/env python3
import importlib.util
import json
import os
import shutil
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gateway_config', ROOT / 'gateway-config.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def run_entrypoint(*command, env, check=True):
    """Run agent-entrypoint.sh, then kill its background helpers: only the container's end would stop them."""
    process = subprocess.Popen([str(ROOT / 'agent-entrypoint.sh'), *command], env=env, text=True,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    try:
        stdout, stderr = process.communicate(timeout=60)
    finally:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    result = subprocess.CompletedProcess(process.args, process.returncode, stdout, stderr)
    if check and result.returncode:
        raise AssertionError(f'agent-entrypoint.sh exited with {result.returncode}: {stderr}')
    return result


class Checks(unittest.TestCase):
    def test_entrypoint_runs_leave_no_background_helpers(self):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        # A host MCP port starts a helper loop on any machine, not only inside ai-box.
        result = run_entrypoint('sh', '-c', 'echo $$; ps -o pid= --ppid $$ | wc -l',
                                env={**os.environ, 'HOST_MCP_PORTS': f'x={port}'})
        group, children = map(int, result.stdout.split())
        self.assertGreater(children, 1)  # more than ps itself
        deadline = time.time() + 5
        while time.time() < deadline:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail('entrypoint helpers are still running')

    def test_host_mcp_relay_restarts_after_socat_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            calls = Path(directory, 'calls')
            calls.touch()
            socat = Path(directory, 'socat')
            socat.write_text(f'#!/bin/sh\necho >>"{calls}"\nexit 130\n')  # as after SIGINT
            socat.chmod(0o755)
            env = {**os.environ, 'HOME': directory, 'PATH': f'{directory}:{os.environ["PATH"]}',
                   'HOST_MCP_PORTS': 'x=1'}
            result = run_entrypoint('sh', '-c', 'for i in $(seq 100); do [ $(wc -l <"$0") -ge 2 ] && break; '
                                    'sleep 0.1; done; wc -l <"$0"', str(calls), env=env)
            self.assertGreaterEqual(int(result.stdout), 2, 'the relay loop gave up after one failure')

    def test_credentials(self):
        env = dict(SOCKS5_HOST='203.0.113.1', SOCKS5_PORT='1080',
                   SOCKS5_USER='user:@ /', SOCKS5_PASS='p$\n:@')
        host, port, url = module.config(env)
        self.assertEqual((host, port), ('203.0.113.1', 1080))
        self.assertIn('user%3A%40%20%2F:p%24%0A%3A%40@', url)
        for key, value in [('SOCKS5_HOST', 'proxy.example.com'),
                           ('SOCKS5_HOST', '1.2.3.4; flush ruleset'),
                           ('SOCKS5_PORT', '0'), ('SOCKS5_PORT', '65536'),
                           ('SOCKS5_USER', ''), ('SOCKS5_PASS', 'é' * 128)]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                module.config({**env, key: value})

    def test_proxy_uri(self):
        for uri in ('socks5://203.0.113.1:1080:user:p%40ss',
                    'socks5://user:p%40ss@203.0.113.1:1080'):
            self.assertEqual(module.config({'SOCKS5_PROXY': uri}),
                             ('203.0.113.1', 1080, 'socks5://user:p%40ss@203.0.113.1:1080'))
        env = {'SOCKS5_PROXY': 'socks5://user:pass@proxy.example:1080'}
        # The gateway never resolves names itself: no address, no startup, no lookup of any kind.
        with patch('socket.getaddrinfo') as lookup, patch('socket.gethostbyname') as legacy, \
                patch('subprocess.run') as request, self.assertRaises(ValueError):
            module.config(env)
        for call in (lookup, legacy, request):
            call.assert_not_called()
        self.assertEqual(module.config({**env, 'SOCKS5_RESOLVED_IP': '203.0.113.3'})[0], '203.0.113.3')
        with self.assertRaises(ValueError):
            module.config({**env, 'SOCKS5_RESOLVED_IP': 'invalid'})
        for uri in ('https://user:pass@203.0.113.1:1080',
                    'socks5://user:pass@203.0.113.1:1080/path',
                    'socks5://user:pass@203.0.113.1:0',
                    'socks5://user:@203.0.113.1:1080'):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                module.config({'SOCKS5_PROXY': uri})

    def test_mihomo_config_keeps_authenticated_proxy_and_managed_tun(self):
        config = module.mihomo_config('203.0.113.1', 1080, 'u:s', 'p$')
        self.assertIn('type: socks5', config)
        self.assertIn('server: 203.0.113.1', config)
        self.assertIn('username: "u:s"', config)
        self.assertIn('password: "p$"', config)
        self.assertIn('file-descriptor: 3', config)
        self.assertIn('auto-route: false', config)
        self.assertIn('stack: gvisor', config)
        self.assertIn('udp: true', config)
        self.assertIn('MATCH,profile-egress', config)
        self.assertNotIn('allow-lan: true', config)

    def test_mihomo_selected_intermediate_is_the_only_dialer_for_profile_exit(self):
        node = {'name': 'profile-egress', 'type': 'socks5', 'server': 'hop.example', 'port': 1080,
                'username': 'hop-user', 'password': 'hop-secret'}
        config = yaml.safe_load(module.mihomo_config('203.0.113.1', 1080, 'exit-user', 'exit-secret', node))
        self.assertEqual([proxy['name'] for proxy in config['proxies']],
                         ['selected-intermediate', 'profile-egress'])
        self.assertEqual(config['proxies'][1]['dialer-proxy'], 'selected-intermediate')
        self.assertEqual(config['rules'], ['MATCH,profile-egress'])
        self.assertEqual(config['proxies'][0]['password'], 'hop-secret')
        self.assertEqual(config['proxies'][1]['password'], 'exit-secret')

    def test_optional_proxy_config_file_has_no_fallback_for_invalid_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'proxies.json'
            path.write_text('{"proxies":[]}')
            self.assertIsNone(module.intermediate_proxy({'MIHOMO_PROXY_CONFIG': str(path)}))
            path.write_text('{"proxies":[{"name":"hop","type":"socks5","server":"203.0.113.2","port":1080}]}')
            self.assertEqual(module.intermediate_proxy({'MIHOMO_PROXY_CONFIG': str(path)})['name'], 'hop')
            path.write_text('{"proxies":[{},{}]}')
            with self.assertRaisesRegex(ValueError, 'invalid selected intermediate proxy'):
                module.intermediate_proxy({'MIHOMO_PROXY_CONFIG': str(path)})

    def test_host_ports_setting(self):
        self.assertEqual(module.host_ports({}), [])
        self.assertEqual(module.host_ports({'HOST_PORTS': ''}), [])
        self.assertEqual(module.host_ports({'HOST_PORTS': '5432, 8080,5432'}), [5432, 8080])
        for bad in ('0', '65536', 'abc', '80 81', '80,,81', '\u00b2', '-1', '80;81'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module.host_ports({'HOST_PORTS': bad})

    def test_blocked_domains_setting(self):
        self.assertEqual(module.blocked_domains({}), [])
        self.assertEqual(module.blocked_domains({'BLOCKED_DOMAINS': ''}), [])
        self.assertEqual(module.blocked_domains({'BLOCKED_DOMAINS': 'Play.GoogleAPIs.com, sentry.io.,sentry.io'}),
                         ['play.googleapis.com', 'sentry.io'])
        for bad in ('.', 'a..b', '-a.com', 'a-.com', 'a b.com', 'a.com,,b.com', 'x"y.com', 'x\ny.com',
                    'a.com\nserver: do-daemonize: yes', '\u043f\u0440\u0438\u043c\u0435\u0440.\u0440\u0444', 'a' * 64 + '.com',
                    'a/b.com', 'a;b.com'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                module.blocked_domains({'BLOCKED_DOMAINS': bad})

    def test_gateway_requires_resolved_address(self):
        result = subprocess.run(['python3', str(ROOT / 'gateway-config.py')], capture_output=True, text=True,
                                env={'PATH': os.environ['PATH'], 'SOCKS5_PROXY': 'socks5://user:secret@proxy.example:1080'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('launcher', result.stderr)
        self.assertNotIn('secret', result.stderr)

    def test_timezone_equivalence(self):
        import sys
        with patch.object(sys, 'path', [str(ROOT), *sys.path]):
            from timezone_guard import timezones_match
        for configured, country, detected, matches in (
            ('America/New_York', 'US', 'America/Detroit', True),
            ('America/Denver', 'US', 'America/Phoenix', False),
            ('America/New_York', 'US', 'America/Los_Angeles', False),
            ('Europe/Amsterdam', 'DE', 'Europe/Berlin', False),
            ('Europe/Kiev', 'UA', 'Europe/Kyiv', True),
            ('Europe/Amsterdam', 'NL', 'Europe/Amsterdam', True),
        ):
            self.assertEqual(timezones_match(configured, country, detected), matches, configured)

    def test_geoip_fallback_and_cache(self):
        import runpy
        import sys
        with patch.object(sys, 'path', [str(ROOT), *sys.path]):
            guard = runpy.run_path(str(ROOT / 'country-guard.py'))
        requests = []
        def curl(args, **kwargs):
            self.assertIn('--reuid=65532', args)
            requests.append(args[-1])
            status = b'200'
            if 'dns-query' in args[-1]:
                data = {'Answer': [{'type': 1, 'data': '192.0.2.1'}]}
            else:
                self.assertIn('--resolve', args)
                data = {'ip': '192.0.2.2', 'timezone': 'Europe/Amsterdam', 'country_code': 'NL'}
                if 'ipinfo.io' in args[-1]:
                    data.update(country='NL', timezone='Europe/Amsterdam')
                    status = b'302'
            return subprocess.CompletedProcess(args, 0, json.dumps(data).encode(), status)

        with patch('subprocess.run', side_effect=curl):
            lookup = guard['lookup_geoip']
            for _ in range(2):
                self.assertEqual(lookup('192.0.2.2'), ('Europe/Amsterdam', 'NL'))
            self.assertEqual(len(requests), 4)
            self.assertIsNone(lookup('192.0.2.3'))
            self.assertIsNone(lookup('192.0.2.3'))
            self.assertEqual(len(requests), 12)

    def test_expected_timezone_validation(self):
        for zone, ok in [('', True), ('Europe/Amsterdam', True), ('../etc/passwd', False), ('zone.tab', False)]:
            proc = subprocess.run(['python3', ROOT / 'country-guard.py', '--validate'],
                                  env=dict(os.environ, EXPECTED_TZ=zone), capture_output=True)
            self.assertEqual(proc.returncode == 0, ok)

    def test_country_validation(self):
        for country, success in [('', True), ('NL', True), ('TR', True), ('ZZ', False), ('NLD', False), ('nl', False)]:
            result = subprocess.run(['python3', str(ROOT / 'country-guard.py'), '--validate'],
                                    env={**os.environ, 'EXPECTED_EXIT_COUNTRY': country},
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, success, country)

    @unittest.skipUnless(shutil.which('docker'), 'needs docker compose')
    def test_profiles_share_images(self):
        env = {**os.environ, 'BOX_HOSTNAME': 'desktop-test', 'TZ': 'UTC', 'BOX_LOCALE': 'en_US.UTF-8',
               'WORKSPACE_DIR': '/tmp', 'HOST_BRIDGE_DIR': '/tmp', 'HOST_PORTS': ''}
        images = set()
        for project in ('ai-box-one', 'ai-box-two'):
            out = subprocess.run(['docker', 'compose', '-f', str(ROOT / 'docker-compose.yml'), '-p', project,
                                  'config', '--format', 'json'], env=env, capture_output=True, check=True).stdout
            config_data = json.loads(out)
            images.add(tuple(sorted((name, svc['image']) for name, svc in config_data['services'].items())))
            self.assertIn('agent-home', config_data['volumes'])
            self.assertNotIn('claude-home', config_data['volumes'])
            environment = config_data['services']['agent']['environment']
            for key in ('DISABLE_GROWTHBOOK', 'DO_NOT_TRACK', 'CLAUDE_CODE_DISABLE_FEEDBACK_SURVEY',
                        'DISABLE_FEEDBACK_COMMAND'):
                self.assertEqual(environment[key], '1')
            self.assertNotIn('CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS', environment)
            self.assertNotIn('CLAUDE_CODE_DISABLE_CURRENT_DATE', environment)
            agent_volumes = config_data['services']['agent']['volumes']
            self.assertTrue(any(v.get('source') == 'agent-home' and v.get('target') == '/home/agent'
                                for v in agent_volumes), agent_volumes)
            self.assertTrue(any(v.get('target') == '/etc/localtime' and v.get('read_only') is True
                                for v in agent_volumes), agent_volumes)
            self.assertTrue(any(str(v.get('source', '')).endswith('/timezone') and v.get('target') == '/etc/timezone'
                                and v.get('read_only') is True for v in agent_volumes), agent_volumes)
            self.assertFalse(any('/home/claude' in str(v) or 'claude-home' in str(v)
                                 for v in agent_volumes), agent_volumes)
        self.assertEqual(len(images), 1)

    def test_environment_scrub(self):
        env = {**os.environ, 'HTTP_PROXY': 'secret', 'https_proxy': 'secret',
               'ALL_PROXY': 'secret', 'ANTHROPIC_BASE_URL': 'secret'}
        result = run_entrypoint('env', env=env).stdout
        self.assertFalse(any(line.split('=')[0].lower().endswith('_proxy') or
                             line.lower().startswith('anthropic_base_url=') for line in result.splitlines()))

    def test_omarchy_skill_link_follows_the_mount(self):
        with tempfile.TemporaryDirectory() as raw:
            home, skills = Path(raw) / 'home', Path(raw) / 'skills'
            links = [home / d / 'skills' / 'omarchy' for d in ('.agents', '.claude')]
            home.mkdir()

            def start():
                run_entrypoint('true', env={**os.environ, 'HOME': str(home), 'AI_BOX_SKILLS_DIR': str(skills)})

            start()
            self.assertEqual(list(home.glob('.*/skills')), [])
            (skills / 'omarchy').mkdir(parents=True)
            (skills / 'omarchy' / 'SKILL.md').write_text('host skill')
            for _ in range(2):
                start()
                for link in links:
                    self.assertEqual((link / 'SKILL.md').read_text(), 'host skill')
            (skills / 'omarchy').rename(skills / 'gone')
            start()
            self.assertFalse(any(link.is_symlink() for link in links))
            # A skill the user installed under this name survives both states.
            links[0].mkdir()
            links[1].symlink_to('../../elsewhere')
            for state in ('gone', 'omarchy'):
                if state == 'omarchy':
                    (skills / 'gone').rename(skills / 'omarchy')
                start()
                self.assertFalse(links[0].is_symlink())
                self.assertEqual(os.readlink(links[1]), '../../elsewhere')

    def test_host_skills_links_follow_the_mount(self):
        with tempfile.TemporaryDirectory() as raw:
            home, skills = Path(raw) / 'home', Path(raw) / 'skills'
            host = skills / 'host'
            home.mkdir()
            (host / 'to-tickets').mkdir(parents=True)
            (host / 'to-tickets' / 'SKILL.md').write_text('tickets skill')
            (host / 'retro').mkdir(parents=True)
            (host / 'retro' / 'SKILL.md').write_text('retro skill')
            (host / 'broken-link').symlink_to('/nonexistent/host/only')
            (host / 'not-a-skill').mkdir()
            (host / 'README.md').write_text('ignore me')
            (skills / 'omarchy').mkdir(parents=True)
            (skills / 'omarchy' / 'SKILL.md').write_text('mounted omarchy')
            (host / 'omarchy').symlink_to('/nonexistent/omarchy')
            # A profile-local skill under the same name is preserved.
            local_retro = home / '.agents' / 'skills' / 'retro'
            local_retro.mkdir(parents=True)
            (local_retro / 'SKILL.md').write_text('local retro')

            def start():
                run_entrypoint('true', env={**os.environ, 'HOME': str(home), 'AI_BOX_SKILLS_DIR': str(skills)})

            start()
            for d in ('.agents', '.claude'):
                root = home / d / 'skills'
                self.assertEqual((root / 'to-tickets' / 'SKILL.md').read_text(), 'tickets skill')
                self.assertEqual((root / 'omarchy' / 'SKILL.md').read_text(), 'mounted omarchy')
                self.assertFalse((root / 'broken-link').exists() or (root / 'broken-link').is_symlink())
                self.assertFalse((root / 'not-a-skill').exists())
                self.assertFalse((root / 'README.md').exists())
            self.assertFalse(local_retro.is_symlink())
            self.assertEqual((local_retro / 'SKILL.md').read_text(), 'local retro')
            self.assertEqual((home / '.claude' / 'skills' / 'retro' / 'SKILL.md').read_text(), 'retro skill')

            # Removing a skill from host cleans up only the managed symlinks we created.
            (host / 'to-tickets').rename(host / '.removed-to-tickets')
            (host / 'retro').rename(host / '.removed-retro')
            start()
            for d in ('.agents', '.claude'):
                self.assertFalse((home / d / 'skills' / 'to-tickets').is_symlink())
            self.assertFalse((home / '.claude' / 'skills' / 'retro').is_symlink())
            self.assertEqual((local_retro / 'SKILL.md').read_text(), 'local retro')

    def test_custom_locale_on_demand_via_locpath(self):
        with tempfile.TemporaryDirectory() as raw:
            env = {**os.environ, 'HOME': raw, 'LANG': 'nl_NL.UTF-8', 'LC_ALL': 'nl_NL.UTF-8'}
            output = run_entrypoint(
                'bash', '-c',
                'python3 -c "import locale; locale.setlocale(locale.LC_ALL, \\"\\"); '
                'print(locale.getlocale())" && locale charmap', env=env).stdout
            lines = output.strip().splitlines()
            self.assertEqual(lines[-1], 'UTF-8')
            self.assertIn('nl_NL', lines[0])
            for bad_loc in ('bad/locale', '..'):
                bad = run_entrypoint('true', check=False,
                                     env={**os.environ, 'HOME': raw, 'LANG': bad_loc, 'LC_ALL': bad_loc})
                self.assertNotEqual(bad.returncode, 0, bad_loc)


    def test_doh_proxy_forwarding_fallback_and_framing(self):
        import runpy
        import socket
        import struct
        import threading
        doh = runpy.run_path(str(ROOT / 'doh-proxy.py'))
        query = b'\x12\x34\x01\x00\x00\x01\x00\x00\x00\x00\x00\x00'
        expected_reply = b'\x12\x34\x81\x80\x00\x01\x00\x01\x00\x00\x00\x00'

        # SERVFAIL preserves TXID and RD bit.
        sf = doh['servfail_response'](query)
        self.assertEqual(sf[:2], b'\x12\x34')
        self.assertEqual(struct.unpack('!H', sf[2:4])[0], 0x8182)
        self.assertEqual(doh['servfail_response'](b'\x12\x34'), b'')
        self.assertEqual(doh['query_upstream'](b'short'), b'')

        # Fallback from failing first upstream to second upstream, plus TXID validation.
        attempts = []

        class FakeResp:
            def __init__(self, status, body):
                self.status = status
                self._body = body

            def read(self, _n=None):
                return self._body

        class FakeConn:
            def __init__(self, ip, hostname, port=443, timeout=4.0, context=None):
                self.ip = ip
                self.hostname = hostname
                self.port = port

            def request(self, method, path, body=None, headers=None):
                attempts.append((self.ip, self.hostname, self.port, method, path, headers.get('Content-Type')))
                if self.ip == '1.1.1.1':
                    raise OSError('blocked')

            def getresponse(self):
                if self.ip == '1.0.0.1':
                    return FakeResp(200, expected_reply)
                return FakeResp(200, b'\x99\x99' + expected_reply[2:])

            def close(self):
                pass

        with patch.dict(doh['query_upstream'].__globals__, {'_PinnedHTTPSConnection': FakeConn}):
            reply = doh['query_upstream'](query, upstreams=('1.1.1.1', '1.0.0.1'), context=object())
            self.assertEqual(reply, expected_reply)
            self.assertEqual([a[0] for a in attempts], ['1.1.1.1', '1.0.0.1'])
            self.assertEqual(attempts[0][1:4], ('cloudflare-dns.com', 443, 'POST'))
            # Mismatched TXID is rejected and falls back to SERVFAIL.
            bad_reply = doh['query_upstream'](query, upstreams=('9.9.9.9',), context=object())
            self.assertEqual(bad_reply, sf)

        # UDP and TCP framing handlers round-trip queries cleanly.
        udp = doh['_UDPServer'](('127.0.0.1', 0), doh['_make_udp_handler'](lambda q: expected_reply if q == query else b''))
        tcp = doh['_TCPServer'](('127.0.0.1', 0), doh['_make_tcp_handler'](lambda q: expected_reply if q == query else b''))
        threading.Thread(target=udp.serve_forever, daemon=True).start()
        threading.Thread(target=tcp.serve_forever, daemon=True).start()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.settimeout(2)
                s.sendto(query, udp.server_address)
                self.assertEqual(s.recv(4096), expected_reply)
            with socket.create_connection(tcp.server_address, timeout=2) as s:
                s.sendall(struct.pack('!H', len(query)) + query)
                hdr = s.recv(2)
                (ln,) = struct.unpack('!H', hdr)
                self.assertEqual(s.recv(ln), expected_reply)
        finally:
            udp.shutdown()
            tcp.shutdown()
            udp.server_close()
            tcp.server_close()


if __name__ == '__main__':
    unittest.main()
