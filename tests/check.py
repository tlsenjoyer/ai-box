#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gateway_config', ROOT / 'gateway-config.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Checks(unittest.TestCase):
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

    def test_gateway_requires_resolved_address(self):
        result = subprocess.run(['python3', str(ROOT / 'gateway-config.py')], capture_output=True, text=True,
                                env={'PATH': os.environ['PATH'], 'DEV_PORTS': '3000',
                                     'SOCKS5_PROXY': 'socks5://user:secret@proxy.example:1080'})
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('launcher', result.stderr)
        self.assertNotIn('secret', result.stderr)

    def test_country_validation(self):
        for country, success in [('', True), ('NL', True), ('TR', True), ('ZZ', False), ('NLD', False), ('nl', False)]:
            result = subprocess.run(['python3', str(ROOT / 'country-guard.py'), '--validate'],
                                    env={**os.environ, 'EXPECTED_EXIT_COUNTRY': country},
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, success, country)

    def launch(self, tmp, doh, env_text='', extra_env=None, current=''):
        """Run the public launcher with fake docker and curl; return (result, calls)."""
        (tmp / '.env').write_text(env_text)
        (tmp / 'calls').unlink(missing_ok=True)
        (tmp / 'calls.lookup').unlink(missing_ok=True)
        docker = tmp / 'docker'
        docker.write_text('#!/usr/bin/env python3\nimport json,os,sys\n'
                          'with open(os.environ["CALLS"], "a") as f:\n'
                          ' f.write(json.dumps([sys.argv[1:],os.environ["WORKSPACE_DIR"],os.environ.get("SOCKS5_RESOLVED_IP")])+"\\n")\n'
                          'if "ps" in sys.argv: print("gateway-id")\n'
                          'if "inspect" in sys.argv: print(os.environ.get("FAKE_INSPECT",""))\n'
                          'if "config" in sys.argv and "--format" in sys.argv: print(json.dumps({"services":{"vpn-gateway":{"environment":{"DEV_PORTS":"3000,5173,8000","SOCKS5_PROXY":os.environ.get("FAKE_PROXY","socks5://u:p@proxy.example:1080")}}}}))\n'
                          'sys.exit(37 if "run" in sys.argv else 0)\n')
        docker.chmod(0o755)
        curl = tmp / 'curl'
        curl.write_text('#!/bin/sh\ntouch "$CALLS.lookup"\nprintf "%s" "$FAKE_DOH"\n')
        curl.chmod(0o755)
        link = tmp / 'box link'
        if not link.exists():
            link.symlink_to(ROOT / 'claude-box')
        env = {**os.environ, 'PATH': str(tmp) + ':' + os.environ['PATH'], 'FAKE_DOH': doh,
               'FAKE_INSPECT': 'SOCKS5_RESOLVED_IP=' + current if current else '',
               'DOCKER_GID': '1000', 'CLAUDE_BOX_ENV': str(tmp / '.env'), 'CALLS': str(tmp / 'calls'),
               **(extra_env or {})}
        result = subprocess.run([str(link), '-p', 'one argument with spaces'], cwd=tmp, env=env,
                                capture_output=True, text=True)
        calls = ([json.loads(line) for line in (tmp / 'calls').read_text().splitlines()]
                 if (tmp / 'calls').exists() else [])
        return result, calls

    def test_launcher(self):
        doh = '{"Answer":[{"type":5,"data":"alias.example"},{"type":1,"data":"203.0.113.9"},{"type":1,"data":"203.0.113.5"}]}'
        with tempfile.TemporaryDirectory(prefix='claude box ') as tmp:
            tmp = Path(tmp)
            result, calls = self.launch(tmp, doh)
            self.assertEqual(result.returncode, 37)
            self.assertEqual(calls[-1][0][-3:], ['claude', '-p', 'one argument with spaces'])
            self.assertTrue(all(call[1] == str(tmp) for call in calls))
            self.assertIn(str(ROOT / 'docker-compose.yml'), calls[-1][0])
            # Deterministic choice: lowest address, never the unordered first answer.
            self.assertEqual(calls[-1][2], '203.0.113.5')
            # A currently running address that is still an answer is kept.
            result, calls = self.launch(tmp, doh, current='203.0.113.9')
            self.assertEqual(calls[-1][2], '203.0.113.9')
            # A running address that left the DNS answers is replaced.
            result, calls = self.launch(tmp, doh, current='203.0.113.77')
            self.assertEqual(calls[-1][2], '203.0.113.5')
            # An externally supplied address never wins over resolution.
            result, calls = self.launch(tmp, doh, extra_env={'SOCKS5_RESOLVED_IP': '198.51.100.7',
                                                             'SOCKS5_BOOTSTRAP_IP': '198.51.100.8'})
            self.assertEqual(calls[-1][2], '203.0.113.5')

    def test_launcher_rejects_manual_proxy_address(self):
        doh = '{"Answer":[{"type":1,"data":"203.0.113.5"}]}'
        with tempfile.TemporaryDirectory(prefix='claude box ') as tmp:
            tmp = Path(tmp)
            for key in ('SOCKS5_BOOTSTRAP_IP', 'SOCKS5_RESOLVED_IP'):
                with self.subTest(key=key):
                    result, calls = self.launch(tmp, doh, env_text=f'SOCKS5_PROXY=x\n{key}=198.51.100.7\n')
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn(key, result.stderr)
                    self.assertIn('URI', result.stderr)
                    self.assertFalse(any('run' in call[0] or 'up' in call[0] for call in calls))
            # An empty leftover line from the old example is harmless.
            result, _ = self.launch(tmp, doh, env_text='SOCKS5_BOOTSTRAP_IP=\n')
            self.assertEqual(result.returncode, 37)

    def test_invalid_proxy_name_is_never_looked_up(self):
        doh = '{"Answer":[{"type":1,"data":"203.0.113.5"}]}'
        with tempfile.TemporaryDirectory(prefix='claude box ') as tmp:
            tmp = Path(tmp)
            for proxy in ('socks5://u:p@bad_name!.example:1080', 'socks5://u:p@:1080'):
                with self.subTest(proxy=proxy):
                    result, calls = self.launch(tmp, doh, extra_env={'FAKE_PROXY': proxy})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse((tmp / 'calls.lookup').exists())
            # A stale setting with a trailing comment still counts; an empty one with a comment does not.
            result, _ = self.launch(tmp, doh, env_text='SOCKS5_BOOTSTRAP_IP=198.51.100.7 # old\n')
            self.assertNotEqual(result.returncode, 0)
            result, _ = self.launch(tmp, doh, env_text='SOCKS5_BOOTSTRAP_IP= # unset\n')
            self.assertEqual(result.returncode, 37)

    def test_launcher_fails_when_proxy_name_does_not_resolve(self):
        with tempfile.TemporaryDirectory(prefix='claude box ') as tmp:
            result, calls = self.launch(Path(tmp), '{"Answer":[]}')
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(any('run' in call[0] or 'up' in call[0] for call in calls))

    def test_environment_scrub(self):
        env = {**os.environ, 'HTTP_PROXY': 'secret', 'https_proxy': 'secret',
               'ALL_PROXY': 'secret', 'ANTHROPIC_BASE_URL': 'secret'}
        result = subprocess.check_output([str(ROOT / 'claude-entrypoint.sh'), 'env'], env=env, text=True)
        self.assertFalse(any(line.split('=')[0].lower().endswith('_proxy') or
                             line.lower().startswith('anthropic_base_url=') for line in result.splitlines()))


if __name__ == '__main__':
    unittest.main()
