#!/usr/bin/env python3
"""Public subscription import/update behavior."""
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
