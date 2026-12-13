#!/usr/bin/env python3
"""Public subscription import/update behavior."""
import base64
import json
import os
import pty
import select
import termios
from pathlib import Path
import subprocess
import tempfile
import threading
import http.server
import stat
import unittest

ROOT = Path(__file__).resolve().parents[1]


class Handler(http.server.BaseHTTPRequestHandler):
    body = b''
    user_agents = []
    def do_GET(self):
        self.user_agents.append(self.headers.get('User-Agent', ''))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(self.body)
    def log_message(self, *_):
        pass


class SubscriptionCLI(unittest.TestCase):
    def test_invalid_yaml_node_preserves_last_good_subscription(self):
        self.assertEqual(self.run_box('--import-subscription', 'work', self.url).returncode, 0)
        path = self.config / 'ai-box' / 'proxies.json'
        before = path.read_bytes()
        for fields in ('type: vless, uuid: bad', 'type: hysteria2, password: [private]',
                       'type: socks5, tls: "false"', 'type: socks5, username: {bad: secret}',
                       'type: socks5, server: bad, server: new'):
            Handler.body = f'proxies: [{{name: A, server: hop.test, port: 443, {fields}}}]'.encode()
            result = self.run_box('--update-subscription', 'work')
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(path.read_bytes(), before)

    def test_bad_share_link_rejects_entire_refresh(self):
        self.assertEqual(self.run_box('--import-subscription', 'work', self.url).returncode, 0)
        path = self.config / 'ai-box' / 'proxies.json'
        before = path.read_bytes()
        first = 'hysteria2://secret@a.test:443#one'
        for bad in ['bad', 'ss://secret@host:80#two', 'vless://wrong@a.test:443#two', first,
                    'hysteria2://secret@a.test:443?fm=x#two', 'hysteria2://secret@a.test:443#bad%xx',
                    'hysteria2://secret@a.test:443?sni=a&sni=b#two', 'hysteria2://secret@a.test:443?sni=invalid%20host#two']:
            with self.subTest(bad=bad):
                Handler.body = base64.b64encode((first + '\n' + bad).encode())
                result = self.run_box('--update-subscription', 'work')
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('secret', result.stderr + result.stdout)
                self.assertEqual(path.read_bytes(), before)

    def test_yaml_preserves_transport_but_drops_provider_routing(self):
        Handler.body = b'''proxies:
  - name: A
    type: vless
    server: x.test
    port: 443
    uuid: 11111111-2222-4333-8444-555555555555
    network: xhttp
    xhttp-opts: {path: /path, mode: auto, reuse-settings: {max-connections: "2"}}
    routing-mark: 1
    interface-name: eth0
    dialer-proxy: DIRECT
'''
        result = self.run_box('--import-subscription', 'work', self.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.config / 'ai-box' / 'proxies.json'
        node = json.loads(path.read_text())['subscriptions']['work']['nodes']['A']
        self.assertEqual(node['xhttp-opts']['reuse-settings']['max-connections'], '2')
        self.assertFalse({'routing-mark', 'interface-name', 'dialer-proxy'} & node.keys())

    def test_base64_import_maps_only_supported_share_links(self):
        links = ('vless://11111111-2222-4333-8444-555555555555@a.test:443?type=tcp&encryption=none'
                 '&security=tls&sni=site.test&flow=xtls-rprx-vision&fp=chrome#A%20node\n'
                 'hysteria2://p%40ss@b.test:8443?sni=b.test&obfs=salamander&obfs-password=private#B')
        Handler.body = base64.b64encode(links.encode())
        result = self.run_box('--import-subscription', 'work', self.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.config / 'ai-box' / 'proxies.json'
        nodes = json.loads(path.read_text())['subscriptions']['work']['nodes']
        self.assertEqual(nodes['A node']['servername'], 'site.test')
        self.assertEqual(nodes['A node']['flow'], 'xtls-rprx-vision')
        self.assertTrue(nodes['A node']['tls'])
        self.assertEqual(nodes['B']['password'], 'p@ss')
        self.assertEqual(nodes['B']['obfs-password'], 'private')
        self.assertNotIn('private', result.stdout + result.stderr)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = Path(self.tmp.name) / 'config'
        self.state = Path(self.tmp.name) / 'state'
        Handler.body = b'proxies:\n  - {name: alpha, type: socks5, server: proxy.test, port: 1080, username: u, password: supersecret}\nrules: ["MATCH,DIRECT"]\ndns: {enable: true}\n'
        self.server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)
        self.url = f'http://127.0.0.1:{self.server.server_port}/sub?token=private'

    def run_box(self, *args):
        return subprocess.run([str(ROOT / 'ai-box'), *args], env={**os.environ,
            'XDG_CONFIG_HOME': str(self.config), 'XDG_STATE_HOME': str(self.state), 'EDITOR': 'true'},
            capture_output=True, text=True, timeout=10)

    def menu(self, *steps):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        before = termios.tcgetattr(slave)
        with subprocess.Popen([str(ROOT / 'ai-box')], stdin=slave, stdout=slave, stderr=slave,
                              start_new_session=True, env={**os.environ,
                              'XDG_CONFIG_HOME': str(self.config), 'XDG_STATE_HOME': str(self.state)}) as box:
            screen = b''
            try:
                for prompt, keys in steps:
                    frame = b''
                    while prompt not in frame:
                        self.assertTrue(select.select([master], [], [], 3)[0], screen)
                        chunk = os.read(master, 65536)
                        frame += chunk
                        screen += chunk
                    os.write(master, keys)
                code = box.wait(timeout=5)
                while select.select([master], [], [], 0)[0]:
                    screen += os.read(master, 65536)
            finally:
                box.kill()
        self.assertEqual(termios.tcgetattr(slave), before)
        self.assertNotIn(b'supersecret', screen)
        self.assertNotIn(b'private', screen)
        return code, screen

    def test_select_same_named_node_by_source_and_cancel_reassignment(self):
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        for source in ('first', 'second'):
            self.assertEqual(self.run_box('--import-subscription', source, self.url).returncode, 0)
        code, screen = self.menu((b'work', b'p'), (b'second/alpha', b'\x1b[B\r'))
        self.assertEqual(code, 0, screen)
        self.assertIn(b'\x1b[44;97m', screen)
        self.assertNotIn(b'> ', screen)
        self.assertIn(b'first/alpha', screen)
        self.assertIn('second/alpha  [work]', self.run_box('--list-proxies').stdout)
        code, screen = self.menu((b'work', b'p'), (b'second/alpha', b'jq'))
        self.assertNotEqual(code, 0)
        self.assertIn('second/alpha  [work]', self.run_box('--list-proxies').stdout)

    def test_menu_add_manual_node(self):
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        yaml = Path(self.tmp.name) / 'node.yaml'
        yaml.write_bytes(Handler.body)
        code, screen = self.menu((b'work', b'p'), (b'Add manual', b'\r'),
                                 (b'YAML file', os.fsencode(yaml) + b'\r'))
        self.assertEqual(code, 0, screen)
        self.assertIn('manual/alpha', self.run_box('--list-proxies').stdout)

    def test_menu_import_refresh_warning_and_replacement(self):
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        code, screen = self.menu((b'work', b'p'), (b'Import subscription', b'j\r'),
                                 (b'Subscription name', b'feed\r'),
                                 (b'URL', self.url.encode() + b'\r'))
        self.assertEqual(code, 0, screen)
        self.assertEqual(self.run_box('--set-proxy', 'work', 'feed', 'alpha').returncode, 0)
        Handler.body = Handler.body.replace(b'alpha', b'beta')
        code, screen = self.menu((b'work', b'p'), (b'Update subscription', b'k\r'),
                                 (b'Update subscription (Enter updates', b'\r'))
        self.assertEqual(code, 0, screen)
        self.assertIn(b'warning: profile work uses removed node alpha', screen)
        code, screen = self.menu((b'work', b'p'), (b'feed/beta', b'\r'))
        self.assertEqual(code, 0, screen)
        self.assertIn(b'feed/alpha (missing)', screen)
        self.assertIn('feed/beta  [work]', self.run_box('--list-proxies').stdout)

    def test_import_sanitizes_provider_policy_and_stores_url_privately(self):
        result = self.run_box('--import-subscription', 'work', self.url)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Handler.user_agents[-1], 'mihomo')
        path = self.config / 'ai-box' / 'proxies.json'
        catalog = json.loads(path.read_text())
        self.assertEqual(catalog['subscriptions']['work']['nodes']['alpha']['type'], 'socks5')
        self.assertEqual(set(catalog), {'manual', 'subscriptions'})
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertNotIn('private', result.stdout + result.stderr)
        self.assertNotIn('supersecret', result.stdout + result.stderr)

    def test_removed_node_warns_only_for_profiles_assigned_to_it(self):
        self.assertEqual(self.run_box('--import-subscription', 'work', self.url).returncode, 0)
        profiles = self.config / 'ai-box' / 'profiles'
        profiles.mkdir(parents=True)
        (profiles / 'assigned.env').write_text('AGENT=claude\nPROXY_SUBSCRIPTION=work\nPROXY_NODE=alpha\n')
        (profiles / 'other.env').write_text('AGENT=claude\nPROXY_SUBSCRIPTION=work\nPROXY_NODE=beta\n')
        Handler.body = b'proxies:\n  - {name: beta, type: socks5, server: proxy.test, port: 1080}\n'
        result = self.run_box('--update-subscription', 'work')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('assigned', result.stderr)
        self.assertNotIn('other', result.stderr)
        self.assertNotIn('private', result.stdout + result.stderr)

    def test_invalid_update_preserves_last_known_good_and_redacts_url(self):
        self.assertEqual(self.run_box('--import-subscription', 'work', self.url).returncode, 0)
        path = self.config / 'ai-box' / 'proxies.json'
        before = path.read_bytes()
        Handler.body = b'proxy-providers: {evil: {url: https://secret.invalid}}\n'
        result = self.run_box('--update-subscription', 'work')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn('private', result.stdout + result.stderr)

    def test_manual_source_cannot_be_shadowed_by_subscription(self):
        result = self.run_box('--import-subscription', 'manual', self.url)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('private', result.stderr)

    def test_invalid_manual_node_does_not_expose_credentials(self):
        yaml = Path(self.tmp.name) / 'node.yaml'
        yaml.write_text('proxies: [{name: bad, type: http, server: hop.test, port: 0, password: topsecret}]')
        result = self.run_box('--add-proxy', str(yaml))
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('topsecret', result.stderr + result.stdout)
        self.assertNotIn('manual/bad', self.run_box('--list-proxies').stdout)

    def test_add_list_assign_and_clear_manual_proxy(self):
        yaml = Path(self.tmp.name) / 'node.yaml'
        yaml.write_text('proxies:\n  - {name: local-hop, type: socks5, server: hop.test, port: 1080, username: u, password: secret}\n')
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        self.assertEqual(self.run_box('--add-proxy', str(yaml)).returncode, 0)
        result = self.run_box('--list-proxies')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('manual/local-hop', result.stdout)
        self.assertNotIn('secret', result.stdout + result.stderr)
        self.assertEqual(self.run_box('--set-proxy', 'work', 'manual', 'local-hop').returncode, 0)
        profile = (self.config / 'ai-box' / 'profiles' / 'work.env').read_text()
        self.assertIn("PROXY_SUBSCRIPTION='manual'", profile)
        self.assertIn("PROXY_NODE='local-hop'", profile)
        self.assertEqual(self.run_box('--clear-proxy', 'work').returncode, 0)
        profile = (self.config / 'ai-box' / 'profiles' / 'work.env').read_text()
        self.assertNotIn('\nPROXY_SUBSCRIPTION=', profile)

    def test_clear_removes_exported_selection(self):
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        profile = self.config / 'ai-box' / 'profiles' / 'work.env'
        profile.write_text(profile.read_text() + 'export PROXY_SUBSCRIPTION=missing\nPROXY_NODE = gone\n')
        self.assertEqual(self.run_box('--clear-proxy', 'work').returncode, 0)
        self.assertNotIn('missing', profile.read_text())
        self.assertNotIn('gone', profile.read_text())

    def test_selected_missing_node_fails_before_docker(self):
        self.assertEqual(self.run_box('--new', 'work', 'claude').returncode, 0)
        profile = self.config / 'ai-box' / 'profiles' / 'work.env'
        profile.write_text(profile.read_text() + 'PROXY_SUBSCRIPTION=missing\nPROXY_NODE=gone\n')
        result = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('missing/gone', result.stderr)
        self.assertNotIn('SOCKS5', result.stderr)


if __name__ == '__main__':
    unittest.main()
