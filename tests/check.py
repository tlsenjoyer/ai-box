#!/usr/bin/env python3
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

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
        with self.assertRaises(ValueError):
            module.config(env)
        self.assertEqual(module.config({**env, 'SOCKS5_BOOTSTRAP_IP': '203.0.113.2'})[0],
                         '203.0.113.2')
        for uri in ('https://user:pass@203.0.113.1:1080',
                    'socks5://user:pass@203.0.113.1:1080/path',
                    'socks5://user:pass@203.0.113.1:0',
                    'socks5://user:@203.0.113.1:1080'):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                module.config({'SOCKS5_PROXY': uri})

    def test_country_validation(self):
        for country, success in [('', True), ('NL', True), ('TR', True), ('ZZ', False), ('NLD', False), ('nl', False)]:
            result = subprocess.run(['python3', str(ROOT / 'country-guard.py'), '--validate'],
                                    env={**os.environ, 'EXPECTED_EXIT_COUNTRY': country},
                                    capture_output=True)
            self.assertEqual(result.returncode == 0, success, country)

    def test_launcher(self):
        with tempfile.TemporaryDirectory(prefix='claude box ') as tmp:
            tmp = Path(tmp)
            (tmp / '.env').touch()
            docker = tmp / 'docker'
            docker.write_text('#!/usr/bin/env python3\nimport json,os,sys\n'
                              'with open(os.environ["CALLS"], "a") as f:\n'
                              ' f.write(json.dumps([sys.argv[1:],os.environ["WORKSPACE_DIR"]])+"\\n")\n'
                              'if "--format" in sys.argv: print(json.dumps({"services":{"vpn-gateway":{"environment":{"DEV_PORTS":"3000,5173,8000"}}}}))\n'
                              'sys.exit(37 if "run" in sys.argv else 0)\n')
            docker.chmod(0o755)
            link = tmp / 'box link'
            link.symlink_to(ROOT / 'claude-box')
            env = {**os.environ, 'PATH': str(tmp) + ':' + os.environ['PATH'],
                   'DOCKER_GID': '1000', 'CLAUDE_BOX_ENV': str(tmp / '.env'), 'CALLS': str(tmp / 'calls')}
            result = subprocess.run([str(link), '-p', 'one argument with spaces'], cwd=tmp, env=env)
            self.assertEqual(result.returncode, 37)
            calls = [json.loads(line) for line in (tmp / 'calls').read_text().splitlines()]
            self.assertEqual(len(calls), 5)
            self.assertEqual(calls[-1][0][-3:], ['claude', '-p', 'one argument with spaces'])
            self.assertTrue(all(call[1] == str(tmp) for call in calls))
            self.assertIn(str(ROOT / 'docker-compose.yml'), calls[-1][0])

    def test_environment_scrub(self):
        env = {**os.environ, 'HTTP_PROXY': 'secret', 'https_proxy': 'secret',
               'ALL_PROXY': 'secret', 'ANTHROPIC_BASE_URL': 'secret'}
        result = subprocess.check_output([str(ROOT / 'claude-entrypoint.sh'), 'env'], env=env, text=True)
        self.assertFalse(any(line.split('=')[0].lower().endswith('_proxy') or
                             line.lower().startswith('anthropic_base_url=') for line in result.splitlines()))


if __name__ == '__main__':
    unittest.main()
