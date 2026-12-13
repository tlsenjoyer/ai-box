#!/usr/bin/env python3
"""Public subscription import/update behavior."""
import base64
import json
import os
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
            'XDG_CONFIG_HOME': str(self.config), 'XDG_STATE_HOME': str(self.state)},
            capture_output=True, text=True, timeout=10)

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


if __name__ == '__main__':
    unittest.main()
