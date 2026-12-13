#!/usr/bin/env python3
"""Public-entry tests: run `ai-box` with a fake `docker` (and `curl`) in PATH."""
import json
import hashlib
import os
from pathlib import Path
import pty
import select
import stat
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
WATCH = ['WORKSPACE_DIR', 'PROJECTS_DIR', 'SOCKS5_RESOLVED_IP', 'BOX_HOSTNAME', 'GIT_AUTHOR_NAME',
         'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL', 'TZ', 'BOX_LOCALE',
         'BLOCKED_DOMAINS', 'HOST_PORTS', 'AGENT', 'EXPECTED_EXIT_COUNTRY', 'HOST_SSH_DIR',
         'PROFILE_PROXY_CONFIG']
FAKE_DOCKER = '''#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
record = {'argv': argv, 'env': {k: os.environ.get(k) for k in %r}}
with open(os.environ['CALLS'], 'a') as f:
    f.write(json.dumps(record) + '\\n')
if 'config' in argv and '--format' in argv:
    env = {}
    for line in open(argv[argv.index('--env-file') + 1]):
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            env[key.strip()] = value.strip().strip("'")
    if os.environ.get('FAKE_PROXY'):
        env['SOCKS5_PROXY'] = os.environ['FAKE_PROXY']
    print(json.dumps({'services': {'vpn-gateway': {'environment': env, 'image': 'ai-box-vpn-gateway', 'build': {'context': '.', 'dockerfile': 'Dockerfile.gateway'}}, 'agent': {'image': 'ai-box-agent', 'build': {'context': '.', 'dockerfile': 'Dockerfile.agent', 'args': {'HOST_UID': os.environ.get('HOST_UID', '1000'), 'HOST_GID': os.environ.get('HOST_GID', '1000')}}}}}))
if 'up' in argv and os.environ.get('FAKE_UNHEALTHY'):
    sys.exit(1)
if 'ps' in argv: print('gateway-id')
if 'inspect' in argv: print(os.environ.get('FAKE_INSPECT', ''))
if 'image' in argv and 'inspect' in argv:
    if os.environ.get('FAKE_IMAGES') == 'missing' and not any('"build"' in line for line in open(os.environ['CALLS'])): sys.exit(1)
    print('sha256:fake-image')
if 'run' in argv and 'vpn-gateway' in argv:
    print('password=secret https://provider.example/token', file=sys.stderr)
    print(os.environ['FAKE_CHECK'])
    sys.exit(0)
if 'run' in argv:
    print(os.environ.get('FAKE_AGENT_OUTPUT', ''))
    time.sleep(float(os.environ.get('FAKE_RUN_DELAY', '0')))
if os.environ.get('FAKE_DOCKER_CHATTER') and any(command in argv for command in ('build', 'up')):
    print(os.environ['FAKE_DOCKER_CHATTER'] + ' ordinary Docker output')
if os.environ.get('FAKE_DOCKER_ERROR') and any(command in argv for command in ('config', 'build', 'up')):
    print(os.environ['FAKE_DOCKER_ERROR'], file=sys.stderr)
    sys.exit(42)
sys.exit(41 if 'build' in argv and os.environ.get('FAKE_BUILD_FAIL') == '1' else 37 if 'run' in argv else 0)
''' % (WATCH,)


class Launcher(unittest.TestCase):
    def test_only_changed_build_inputs_rebuild_their_image(self):
        import shutil
        repo = self.tmp / 'repo'
        shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns('.git', '__pycache__', 'mihomo-sub.txt'))
        self.link = repo / 'ai-box'
        self.profile('work')

        def builds(**env):
            result, calls = self.run_box('work', **env)
            self.assertEqual(result.returncode, 37, result.stderr)
            return [c['argv'][c['argv'].index('build') + 1:] for c in calls if 'build' in c['argv']]

        self.assertTrue(builds())
        self.profile('work', EXPECTED_EXIT_COUNTRY='NL')
        self.assertEqual(builds(), [])
        for filename, service in [('Dockerfile.agent', 'agent'), ('entrypoint.sh', 'vpn-gateway')]:
            with (repo / filename).open('a') as stream:
                stream.write('# change\n')
            self.assertEqual(builds(), [[service]])
        self.assertEqual(builds(HOST_UID='5042'), [['agent']])

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(prefix='ai box ')
        self.addCleanup(self.dir.cleanup)
        self.tmp = Path(self.dir.name)
        self.home = self.tmp / 'home'
        (self.home / '.ssh').mkdir(parents=True)
        (self.home / 'dev').mkdir()
        (self.home / 'work').mkdir()
        self.bin = self.tmp / 'bin'
        self.bin.mkdir()
        (self.bin / 'docker').write_text(FAKE_DOCKER)
        (self.bin / 'curl').write_text('#!/bin/sh\ntouch "$CALLS.lookup"\nprintf "%s" "$FAKE_DOH"\n')
        (self.bin / 'editor').write_text('#!/bin/sh\nprintf "%s\\n" "$1" > "$CALLS.editor"\n')
        for tool in self.bin.iterdir():
            tool.chmod(0o755)
        (self.tmp / 'gitconfig').write_text('[user]\n\tname = Host Person\n\temail = host@example.com\n')
        self.cwd = self.home / 'work'
        link = self.tmp / 'ai box link'
        link.symlink_to(ROOT / 'ai-box')
        self.link = link
        self.calls = self.tmp / 'calls'
        self.config = self.tmp / 'config'
        self.state = self.tmp / 'state'
        self.profiles = self.config / 'ai-box' / 'profiles'

    def profile(self, name, agent='claude', proxy='socks5://u:p@203.0.113.1:1080', **extra):
        self.profiles.mkdir(parents=True, exist_ok=True)
        values = {'AGENT': agent, 'PROJECTS_DIR': '~/dev', 'SOCKS5_PROXY': f"'{proxy}'", **extra}
        values = {k: v for k, v in values.items() if v is not None}
        path = self.profiles / f'{name}.env'
        path.write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
        return path

    def env(self, **extra):
        return {**os.environ, 'PATH': f'{self.bin}:{os.environ["PATH"]}', 'HOME': str(self.home),
                'XDG_CONFIG_HOME': str(self.config), 'XDG_STATE_HOME': str(self.state),
                'GIT_CONFIG_GLOBAL': str(self.tmp / 'gitconfig'), 'DOCKER_GID': '1000',
                'CALLS': str(self.calls), 'EDITOR': str(self.bin / 'editor'), 'VISUAL': '',
                'FAKE_DOH': '', **extra}

    def run_box(self, *args, **extra):
        self.calls.unlink(missing_ok=True)
        (self.tmp / 'calls.lookup').unlink(missing_ok=True)
        result = subprocess.run([str(self.link), *args], cwd=self.cwd, env=self.env(**extra),
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        calls = ([json.loads(line) for line in self.calls.read_text().splitlines()]
                 if self.calls.exists() else [])
        return result, calls

    def final_run(self, calls):
        runs = [c for c in calls if 'run' in c['argv']]
        return runs[-1] if runs else None

    def test_check_invalid_settings(self):
        self.profile('work', proxy='socks5://secret:private@bad')
        result, calls = self.run_box('--check', 'work')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.splitlines(), ['Configuration: failed', 'Intermediate: skipped',
                         'SOCKS5: skipped', 'DNS: skipped', 'Country: skipped'])
        self.assertNotIn('private', result.stdout + result.stderr)
        self.assertIsNone(self.final_run(calls))

    def test_check_direct_route(self):
        self.profile('work')
        result, calls = self.run_box('--verbose', '--check', 'work', FAKE_CHECK='Configuration: ok\nSOCKS5: ok\nDNS: ok')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['Configuration: ok', 'Intermediate: skipped',
                         'SOCKS5: ok', 'DNS: ok', 'Country: skipped'])
        self.assertNotIn('secret', result.stderr + result.stdout)
        self.assertNotIn('provider.example', result.stderr + result.stdout)
        self.assertFalse(any('up' in c['argv'] or 'agent' in c['argv'] for c in calls))
        _, calls = self.run_box('--check', 'work', FAKE_CHECK='Configuration: ok\nSOCKS5: ok\nDNS: ok')
        self.assertFalse(any('build' in c['argv'] or '--build' in c['argv'] for c in calls))

    def test_gateway_failure_suggests_check(self):
        self.profile('work')
        result, _ = self.run_box('work', FAKE_UNHEALTHY='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ai-box --check work', result.stderr)

    # --- stopping ------------------------------------------------------------
    def test_down_stops_the_profile_project_without_other_settings(self):
        self.profile('work', COMPOSE_PROJECT='custom-proj')
        result, calls = self.run_box('--down', 'work')
        self.assertEqual(result.returncode, 0, result.stderr)
        downs = [c for c in calls if 'down' in c['argv']]
        self.assertEqual(len(downs), 1)
        argv = downs[0]['argv']
        self.assertEqual(argv[argv.index('-p') + 1], 'custom-proj')
        self.assertNotIn('--volumes', argv)
        self.assertNotIn('-v', argv)
        self.assertFalse([c for c in calls if 'run' in c['argv'] or 'up' in c['argv']])

    def test_down_unknown_profile_fails(self):
        result, calls = self.run_box('--down', 'nope')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('not found', result.stderr)
        self.assertEqual(calls, [])

    # --- creating profiles -------------------------------------------------
    def test_new_profile_from_template(self):
        result, _ = self.run_box('--new', 'work', 'claude')
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.profiles / 'work.env'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.profiles.stat().st_mode), 0o700)
        text = path.read_text()
        self.assertIn('\nAGENT=claude\n', '\n' + text)
        self.assertIn('\nPROJECTS_DIR=~/dev\n', '\n' + text)
        # Defaults are visible but commented out.
        self.assertIn('\n#TZ=Europe/Amsterdam\n', text)
        self.assertIn('\n#BOX_LOCALE=en_US.UTF-8\n', text)
        self.assertIn('\n#ALLOW_SHARED_PROXY=0\n', text)
        self.assertEqual((self.tmp / 'calls.editor').read_text().strip(), str(path))

    def test_new_agy_profile_template(self):
        self.run_box('--new', 'agy1', 'agy')
        text = (self.profiles / 'agy1.env').read_text()
        self.assertIn('\nAGENT=agy\n', text)
        self.assertNotIn('\nAGENT=claude\n', text)

    def test_new_profile_refuses_overwrite_and_bad_names(self):
        self.run_box('--new', 'work', 'claude')
        path = self.profiles / 'work.env'
        path.write_text('AGENT=claude\n# mine\n')
        result, _ = self.run_box('--new', 'work', 'claude')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_text(), 'AGENT=claude\n# mine\n')
        for name in ('-x', '--ports', 'a b', 'a/b', '.hidden', '', 'Work'):
            with self.subTest(name=name):
                result, _ = self.run_box('--new', name, 'claude')
                self.assertNotEqual(result.returncode, 0)
        result, _ = self.run_box('--new', 'other', 'gemini')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.profiles / 'other.env').exists())

    # --- launching ----------------------------------------------------------
    def test_launch_passes_arguments_and_project_name(self):
        self.profile('work')
        result, calls = self.run_box('work', '-p', 'one argument with spaces')
        self.assertEqual(result.returncode, 37, result.stderr)
        run = self.final_run(calls)
        self.assertEqual(run['argv'][-3:], ['claude', '-p', 'one argument with spaces'])
        self.assertIn('ai-box-work', run['argv'])
        self.assertEqual(run['env']['WORKSPACE_DIR'], str(self.cwd))
        self.assertEqual(run['env']['AGENT'], 'claude')
        self.assertIn(str(ROOT / 'docker-compose.yml'), run['argv'])

    def test_launch_writes_private_persistent_selected_proxy_config(self):
        node_file = self.tmp / 'node.yaml'
        node_file.write_text('proxies:\n  - {name: hop, type: socks5, server: hop.example, port: 1080, username: user, password: private, tls: true}\n')
        added = subprocess.run([str(self.link), '--add-proxy', str(node_file)], cwd=self.cwd, env=self.env(),
                               capture_output=True, text=True, timeout=10)
        self.assertEqual(added.returncode, 0, added.stderr)
        self.profile('work')
        _, code, calls = self.pick([b'p', b'\r'], until=b'> work')
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        result, calls = self.run_box('work', FAKE_DOH='{"Answer":[{"type":1,"data":"203.0.113.9"}]}')
        self.assertEqual(result.returncode, 37, result.stderr)
        config_path = Path(calls[0]['env']['PROFILE_PROXY_CONFIG'])
        self.assertEqual(config_path, self.state / 'ai-box' / 'profiles' / 'work' / 'proxies.json')
        self.assertEqual(config_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(config_path.parent.stat().st_mode & 0o777, 0o700)
        config = json.loads(config_path.read_text())
        self.assertEqual(config['proxies'][0]['name'], 'hop')
        self.assertEqual(config['proxies'][0]['server'], '203.0.113.9')
        self.assertEqual(config['proxies'][0]['servername'], 'hop.example')
        self.assertEqual(config['proxies'][0]['password'], 'private')

    def test_quiet_launch_hides_docker_chatter_and_keeps_agent_status(self):
        self.profile('work', EXPECTED_EXIT_COUNTRY='NL')
        result, _ = self.run_box('work', '--flag', 'value with spaces', FAKE_DOCKER_CHATTER='1')
        self.assertEqual(result.returncode, 37)
        self.assertNotIn('ordinary Docker output', result.stdout + result.stderr)
        self.assertIn('work', result.stdout)
        self.assertIn('claude', result.stdout)
        self.assertIn('NL', result.stdout)
        self.assertIn('expected', result.stdout)

    def test_verbose_is_before_profile_and_shows_docker_output_without_changing_args(self):
        self.profile('work')
        result, calls = self.run_box('--verbose', 'work', '--flag', 'value with spaces',
                                     FAKE_DOCKER_CHATTER='1')
        self.assertEqual(result.returncode, 37)
        self.assertIn('ordinary Docker output', result.stdout + result.stderr)
        self.assertEqual(self.final_run(calls)['argv'][-4:], ['agent', 'claude', '--flag', 'value with spaces'])

    def test_docker_failure_reports_stage_and_redacts_proxy_credentials(self):
        self.profile('work', proxy='socks5://private-user:private-password@203.0.113.1:1080')
        result, _ = self.run_box('work', FAKE_DOCKER_ERROR='failed socks5://private-user:private-password@203.0.113.1:1080')
        self.assertEqual(result.returncode, 42)
        self.assertIn('failed', result.stderr)
        self.assertNotIn('private-password', result.stdout + result.stderr)
        self.assertNotIn('private-user', result.stdout + result.stderr)

    def test_verbose_docker_failure_also_redacts_proxy_credentials(self):
        self.profile('work', proxy='socks5://private-user:private-password@203.0.113.1:1080')
        result, _ = self.run_box('--verbose', 'work', FAKE_DOCKER_ERROR='failed socks5://private-user:private-password@203.0.113.1:1080')
        self.assertEqual(result.returncode, 42)
        self.assertIn('failed', result.stderr)
        self.assertNotIn('private-password', result.stdout + result.stderr)
        self.assertNotIn('private-user', result.stdout + result.stderr)

    def test_verbose_redacts_separate_credentials_in_docker_output(self):
        self.profile('work', proxy='socks5://private-user:private-password@203.0.113.1:1080')
        result, _ = self.run_box('--verbose', 'work', FAKE_DOCKER_CHATTER='private-user private-password')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertNotIn('private-', result.stdout + result.stderr)
        self.assertIn('ordinary Docker output', result.stdout + result.stderr)

    def test_tty_launch_updates_progress_and_prints_ready_line_before_agent(self):
        self.profile('work', EXPECTED_EXIT_COUNTRY='NL')
        self.calls.unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link), 'work', '--flag', 'kept'],
                      self.env(FAKE_AGENT_OUTPUT='agent started', FAKE_RUN_DELAY='0.2'))
        screen = bytearray()
        deadline = time.time() + 15
        while time.time() < deadline:
            ready, _, _ = select.select([fd], [], [], 0.1)
            if ready:
                try:
                    screen.extend(os.read(fd, 65536))
                except OSError:
                    break
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                self.assertEqual(os.waitstatus_to_exitcode(status), 37)
                break
        else:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            self.fail('profile launch did not complete')
        text = screen.decode(errors='replace')
        self.assertIn('\r', text)
        self.assertIn('Ready: profile work, agent claude, expected country NL, gateway ready', text)
        self.assertLess(text.index('gateway ready'), text.index('agent started'))
        self.assertEqual(self.final_run(self.read_calls())['argv'][-3:], ['claude', '--flag', 'kept'])

    def test_build_is_skipped_after_success_and_forced_by_option(self):
        self.profile('work')
        first, calls = self.run_box('work')
        self.assertEqual(first.returncode, 37, first.stderr)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)
        result, calls = self.run_box('work')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertFalse([c for c in calls if 'build' in c['argv']])
        result, calls = self.run_box('--verbose', 'work')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertFalse([c for c in calls if 'build' in c['argv']])
        self.assertIn('skipping build', result.stdout + result.stderr)
        result, calls = self.run_box('--build', 'work')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)

    def test_build_retries_after_failure_and_when_an_image_is_missing(self):
        self.profile('work')
        result, calls = self.run_box('work', FAKE_BUILD_FAIL='1')
        self.assertEqual(result.returncode, 41)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)
        result, calls = self.run_box('work')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)
        result, calls = self.run_box('work', FAKE_IMAGES='missing')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)

    def test_compose_project_override_binds_old_volumes(self):
        self.profile('work', COMPOSE_PROJECT='claude-box')
        _, calls = self.run_box('work')
        self.assertIn('claude-box', self.final_run(calls)['argv'])
        self.assertNotIn('ai-box-work', self.final_run(calls)['argv'])

    def test_required_settings(self):
        for missing in ('AGENT', 'PROJECTS_DIR'):
            with self.subTest(missing=missing):
                self.profile('work', **{missing: None})
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(missing, result.stderr)
                self.assertIsNone(self.final_run(calls))
        self.profile('work', AGENT='gemini')
        result, _ = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('AGENT', result.stderr)
        result, _ = self.run_box('absent')
        self.assertNotEqual(result.returncode, 0)

    def test_projects_dir_expansion_and_home_guard(self):
        self.profile('work')
        _, calls = self.run_box('work')
        self.assertEqual(self.final_run(calls)['env']['PROJECTS_DIR'], str(self.home / 'dev'))
        for bad in ('~', str(self.home), str(self.home.parent), 'relative/dir'):
            with self.subTest(bad=bad):
                self.profile('work', PROJECTS_DIR=bad)
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIsNone(self.final_run(calls))

    def test_shared_proxy_guard_sees_the_legacy_split_fields(self):
        self.profile('one', proxy='socks5://u:p@203.0.113.1:1080')
        self.profile('two', SOCKS5_PROXY=None, SOCKS5_HOST='203.0.113.1', SOCKS5_PORT='1080',
                     SOCKS5_USER='u', SOCKS5_PASS='p')
        result, calls = self.run_box('two')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('same SOCKS5 proxy', result.stderr)
        self.assertNotIn('203.0.113.1', result.stderr)

    def test_proxy_key_is_the_same_for_every_spelling_of_one_proxy(self):
        sys.path.insert(0, str(ROOT))
        import profiles
        legacy = {'SOCKS5_HOST': 'Proxy.Example', 'SOCKS5_PORT': '1080', 'SOCKS5_USER': 'u', 'SOCKS5_PASS': 'p'}
        for uri in ('socks5://u:p@proxy.example:1080', 'socks5://Proxy.Example:1080:u:p'):
            with self.subTest(uri=uri):
                self.assertEqual(profiles.proxy_key({'SOCKS5_PROXY': uri}), profiles.proxy_key(legacy))
        self.assertNotEqual(profiles.proxy_key({'SOCKS5_PROXY': 'socks5://proxy.example:1081:u:p'}),
                            profiles.proxy_key(legacy))
        self.assertNotEqual(profiles.proxy_key({'SOCKS5_PROXY': 'junk'}), profiles.proxy_key({'SOCKS5_PROXY': 'junk2'}))

    def test_shared_proxy_guard(self):
        shared = 'socks5://u:topsecret@203.0.113.1:1080'
        self.profile('one', proxy=shared)
        self.profile('two', proxy=shared)
        self.profile('other-agent', agent='agy', proxy=shared)
        result, calls = self.run_box('two')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('one', result.stderr)
        self.assertNotIn('topsecret', result.stdout + result.stderr)
        self.assertNotIn('203.0.113.1', result.stdout + result.stderr)
        self.assertIsNone(self.final_run(calls))
        # A different agent may share the proxy without any setting.
        result, calls = self.run_box('other-agent')
        self.assertEqual(result.returncode, 37, result.stderr)
        # Explicit opt-in allows the exception.
        self.profile('two', proxy=shared, ALLOW_SHARED_PROXY='1')
        result, calls = self.run_box('two')
        self.assertEqual(result.returncode, 37, result.stderr)

    def test_two_profiles_cannot_share_a_compose_project(self):
        self.profile('one', COMPOSE_PROJECT='claude-box')
        self.profile('two', proxy='socks5://u:p@203.0.113.2:1080', COMPOSE_PROJECT='claude-box')
        result, calls = self.run_box('two')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('one', result.stderr)
        self.assertIsNone(self.final_run(calls))
        # The derived name of one profile cannot be claimed by another either.
        self.profile('three', proxy='socks5://u:p@203.0.113.3:1080', COMPOSE_PROJECT='ai-box-one')
        self.profile('one')
        result, _ = self.run_box('three')
        self.assertNotEqual(result.returncode, 0)

    def test_unquoted_dollar_is_refused_without_echoing_the_value(self):
        self.profile('work', proxy='socks5://u:pa$sword99@203.0.113.1:1080')
        (self.profiles / 'work.env').write_text(
            'AGENT=claude\nPROJECTS_DIR=~/dev\nSOCKS5_PROXY=socks5://u:pa$sword99@203.0.113.1:1080\n')
        result, calls = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('SOCKS5_PROXY', result.stderr)
        self.assertNotIn('sword99', result.stdout + result.stderr)
        self.assertIsNone(self.final_run(calls))
        # Single quotes are the documented safe form.
        self.profile('work', proxy='socks5://u:pa$sword99@203.0.113.1:1080')
        self.assertEqual(self.run_box('work')[0].returncode, 37)

    def test_uppercase_profile_file_gets_a_naming_hint(self):
        self.profile('work')
        (self.profiles / 'Work.env').write_text((self.profiles / 'work.env').read_text())
        result, _ = self.run_box('Work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('lowercase', result.stderr)

    def test_dev_ports_is_refused_with_a_pointer_to_the_replacement(self):
        self.profile('work', DEV_PORTS='3000')
        result, calls = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('DEV_PORTS', result.stderr)
        self.assertIn('HOST_PORTS', result.stderr)
        self.assertIsNone(self.final_run(calls))

    def test_host_ports_are_validated_and_passed_to_the_gateway(self):
        for bad in ('0', '70000', 'abc', '80,,81', '\u00b2'):
            with self.subTest(bad=bad):
                self.profile('work', HOST_PORTS=bad)
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('HOST_PORTS', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertIsNone(self.final_run(calls))
        self.profile('work', HOST_PORTS="'5432, 8080'")
        self.assertEqual(self.final_run(self.run_box('work')[1])['env']['HOST_PORTS'], '5432, 8080')
        self.profile('work')
        self.assertEqual(self.final_run(self.run_box('work')[1])['env']['HOST_PORTS'], '')

    def test_blocked_domains_default_per_agent_and_override(self):
        agy_default = 'play.googleapis.com,sentry.io'
        claude_default = 'datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com'
        self.profile('gem', agent='agy')
        self.profile('cl', proxy='socks5://u:p@203.0.113.2:1080')
        self.assertEqual(self.final_run(self.run_box('gem')[1])['env']['BLOCKED_DOMAINS'], agy_default)
        self.assertEqual(self.final_run(self.run_box('cl')[1])['env']['BLOCKED_DOMAINS'], claude_default)
        self.profile('gem', agent='agy', BLOCKED_DOMAINS='example.org')
        self.assertEqual(self.final_run(self.run_box('gem')[1])['env']['BLOCKED_DOMAINS'], 'example.org')
        # An explicit empty value switches the list off; it does not fall back to the default.
        self.profile('gem', agent='agy', BLOCKED_DOMAINS='')
        self.assertEqual(self.final_run(self.run_box('gem')[1])['env']['BLOCKED_DOMAINS'], '')
        self.profile('cl', proxy='socks5://u:p@203.0.113.2:1080', BLOCKED_DOMAINS='')
        self.assertEqual(self.final_run(self.run_box('cl')[1])['env']['BLOCKED_DOMAINS'], '')

    def test_template_shows_the_blocked_domains_default(self):
        self.run_box('--new', 'gem', 'agy')
        self.run_box('--new', 'cl', 'claude')
        self.assertIn('\n#BLOCKED_DOMAINS=play.googleapis.com,sentry.io\n', (self.profiles / 'gem.env').read_text())
        self.assertIn('\n#BLOCKED_DOMAINS=datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com\n',
                      (self.profiles / 'cl.env').read_text())

    def test_invalid_blocked_domains_are_refused(self):
        for bad in ('a b.com', 'x"y.com', 'bad..com', '-x.com'):
            with self.subTest(bad=bad):
                self.profile('gem', agent='agy', BLOCKED_DOMAINS=f"'{bad}'")
                result, calls = self.run_box('gem')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('BLOCKED_DOMAINS', result.stderr)
                self.assertIsNone(self.final_run(calls))

    def test_agy_profile_starts_antigravity(self):
        self.profile('gem', agent='agy')
        run = self.final_run(self.run_box('gem', '--model', 'x')[1])
        self.assertEqual(run['argv'][-3:], ['agy', '--model', 'x'])

    def test_compose_publishes_no_ports(self):
        self.profile('work')
        _, calls = self.run_box('work')
        for call in calls:
            self.assertFalse([a for a in call['argv'] if a.endswith('ports.json')], call['argv'])

    def test_port_bridge_runs_for_the_session_against_the_gateway(self):
        self.profile('work')
        _, calls = self.run_box('work', FAKE_RUN_DELAY='3', FAKE_INSPECT='172.18.0.2')
        bridge_calls = [c['argv'] for c in calls if c['argv'][:1] in (['exec'], ['inspect'])]
        self.assertTrue(bridge_calls, 'the port bridge never queried the gateway')
        self.assertTrue(all('gateway-id' in argv for argv in bridge_calls), bridge_calls)
        # Nothing survives the session: the per-profile state file is gone.
        self.assertFalse(list(self.state.rglob('ports.json')))

    # --- ai-box --ports ---------------------------------------------------------
    def write_ports_state(self, name, pid, forwarded=(), waiting=(), error=None):
        directory = self.state / 'ai-box' / 'profiles' / name
        directory.mkdir(parents=True, exist_ok=True)
        (directory / 'ports.json').write_text(json.dumps(
            {'pid': pid, 'container': 'c', 'forwarded': list(forwarded), 'waiting': list(waiting), 'error': error}))

    def dead_pid(self):
        process = subprocess.Popen(['true'])
        process.wait()
        return process.pid

    def test_ports_lists_active_and_waiting_forwards_of_all_profiles(self):
        self.write_ports_state('work', os.getpid(), forwarded=[3000, 5173], waiting=[8000])
        self.write_ports_state('other', os.getpid(), forwarded=[9000])
        result, calls = self.run_box('--ports')
        self.assertEqual(result.returncode, 0, result.stderr)
        rows = [line.split() for line in result.stdout.splitlines()]
        self.assertIn(['work', '3000', 'forwarded'], rows)
        self.assertIn(['work', '5173', 'forwarded'], rows)
        self.assertIn(['work', '8000', 'waiting'], rows)
        self.assertIn(['other', '9000', 'forwarded'], rows)
        self.assertEqual(calls, [])

    def test_ports_ignores_stale_state_and_says_when_empty(self):
        self.write_ports_state('gone', self.dead_pid(), forwarded=[3000])
        result, _ = self.run_box('--ports')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('3000', result.stdout)
        self.assertIn('no active', result.stdout)

    def test_ports_reports_a_bridge_error(self):
        self.write_ports_state('work', os.getpid(), error='gateway has no address yet')
        result, _ = self.run_box('--ports')
        self.assertIn('gateway has no address yet', result.stdout)

    def test_hostname_is_persistent_distinct_and_overridable(self):
        self.profile('one')
        self.profile('two', proxy='socks5://u:p@203.0.113.2:1080')
        self.profile('named', proxy='socks5://u:p@203.0.113.3:1080', BOX_HOSTNAME='my-pc')
        first = self.final_run(self.run_box('one')[1])['env']['BOX_HOSTNAME']
        self.assertRegex(first, r'^desktop-[a-z0-9]{6,}$')
        self.assertEqual(self.final_run(self.run_box('one')[1])['env']['BOX_HOSTNAME'], first)
        self.assertNotEqual(self.final_run(self.run_box('two')[1])['env']['BOX_HOSTNAME'], first)
        self.assertEqual(self.final_run(self.run_box('named')[1])['env']['BOX_HOSTNAME'], 'my-pc')
        self.assertNotIn(first, (self.profiles / 'one.env').read_text())

    def test_damaged_hostname_state_is_regenerated(self):
        self.profile('one')
        state = self.state / 'ai-box' / 'profiles' / 'one'
        state.mkdir(parents=True)
        (state / 'hostname').write_text('\n')
        hostname = self.final_run(self.run_box('one')[1])['env']['BOX_HOSTNAME']
        self.assertRegex(hostname, r'^desktop-[a-z0-9]{6,}$')
        self.assertEqual((state / 'hostname').read_text().strip(), hostname)

    def test_agent_commits_with_the_host_git_identity(self):
        self.profile('plain')
        env = self.final_run(self.run_box('plain')[1])['env']
        self.assertEqual((env['GIT_AUTHOR_NAME'], env['GIT_AUTHOR_EMAIL']), ('Host Person', 'host@example.com'))
        self.assertEqual((env['GIT_COMMITTER_NAME'], env['GIT_COMMITTER_EMAIL']), ('Host Person', 'host@example.com'))

    def test_removed_git_identity_settings_are_refused(self):
        for key in ('GIT_NAME', 'GIT_EMAIL'):
            self.profile('own', **{key: 'own'})
            result, calls = self.run_box('own')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(key, result.stderr)
            self.assertIn('host git identity', result.stderr)
            self.assertIsNone(self.final_run(calls))

    def test_session_import_only_for_claude(self):
        self.profile('agy1', agent='agy')
        result, calls = self.run_box('agy1', '--import-sessions')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Antigravity', result.stderr)
        self.assertIsNone(self.final_run(calls))

    # --- proxy name resolution through the public entry ---------------------
    def test_proxy_name_resolution(self):
        doh = '{"Answer":[{"type":5,"data":"alias.example"},{"type":1,"data":"203.0.113.9"},{"type":1,"data":"203.0.113.5"}]}'
        self.profile('work', proxy='socks5://u:p@proxy.example:1080')
        run = self.final_run(self.run_box('work', FAKE_DOH=doh)[1])
        self.assertEqual(run['env']['SOCKS5_RESOLVED_IP'], '203.0.113.5')
        run = self.final_run(self.run_box('work', FAKE_DOH=doh, FAKE_INSPECT='SOCKS5_RESOLVED_IP=203.0.113.9')[1])
        self.assertEqual(run['env']['SOCKS5_RESOLVED_IP'], '203.0.113.9')
        run = self.final_run(self.run_box('work', FAKE_DOH=doh, FAKE_INSPECT='SOCKS5_RESOLVED_IP=203.0.113.77')[1])
        self.assertEqual(run['env']['SOCKS5_RESOLVED_IP'], '203.0.113.5')
        run = self.final_run(self.run_box('work', FAKE_DOH=doh, SOCKS5_RESOLVED_IP='198.51.100.7',
                                          SOCKS5_BOOTSTRAP_IP='198.51.100.8')[1])
        self.assertEqual(run['env']['SOCKS5_RESOLVED_IP'], '203.0.113.5')

    def test_stale_proxy_address_setting_is_rejected(self):
        for key in ('SOCKS5_BOOTSTRAP_IP', 'SOCKS5_RESOLVED_IP'):
            with self.subTest(key=key):
                self.profile('work', **{key: '198.51.100.7'})
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertIn('URI', result.stderr)
                self.assertIsNone(self.final_run(calls))
        self.profile('work', SOCKS5_BOOTSTRAP_IP='')
        self.assertEqual(self.run_box('work')[0].returncode, 37)

    def test_invalid_proxy_name_is_never_looked_up(self):
        for proxy in ('socks5://u:p@bad_name!.example:1080', 'socks5://u:p@:1080'):
            with self.subTest(proxy=proxy):
                self.profile('work', proxy=proxy)
                result, _ = self.run_box('work', FAKE_DOH='{"Answer":[{"type":1,"data":"203.0.113.5"}]}')
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.tmp / 'calls.lookup').exists())

    def test_unresolvable_proxy_name_stops_before_start(self):
        self.profile('work', proxy='socks5://u:p@proxy.example:1080')
        result, calls = self.run_box('work', FAKE_DOH='{"Answer":[]}')
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any('up' in c['argv'] or 'run' in c['argv'] for c in calls))

    # --- listing -------------------------------------------------------------
    def test_list_without_terminal(self):
        self.profile('zeta', EXPECTED_EXIT_COUNTRY='NL')
        self.profile('alpha', agent='agy', proxy='socks5://u:p@203.0.113.2:1080')
        result, calls = self.run_box()
        self.assertNotEqual(result.returncode, 0)
        lines = [row.split() for row in result.stdout.splitlines() if row.strip()]
        self.assertEqual([row[0] for row in lines], ['alpha', 'zeta'])
        self.assertEqual(lines[0][1], 'agy')
        self.assertEqual(lines[1][1:3], ['claude', 'NL'])
        self.assertNotIn('203.0.113', result.stdout + result.stderr)
        self.assertIsNone(self.final_run(calls))

    def test_hint_without_profiles(self):
        result, calls = self.run_box()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('--new', result.stdout + result.stderr)
        self.assertEqual(calls, [])

    # --- interactive selection ----------------------------------------------
    def pick(self, keys, until=b'gamma'):
        """Drive the selector under a pseudo-terminal; return (screen, exit code, calls)."""
        self.calls.unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link)], self.env())
        screen = b''

        def read(until=None, wait=5):
            nonlocal screen
            deadline = time.time() + wait
            while time.time() < deadline:
                ready, _, _ = select.select([fd], [], [], 0.1)
                if ready:
                    try:
                        data = os.read(fd, 65536)
                    except OSError:
                        return
                    if not data:
                        return
                    screen += data
                if until and until in screen:
                    return
        read(until=until)
        initial = screen
        for key in keys:
            os.write(fd, key)
            if key == b'p':
                read(until=b'Intermediate proxy for')
            else:
                time.sleep(0.15)
        read(wait=3)
        _, status = os.waitpid(pid, 0)
        calls = ([json.loads(line) for line in self.calls.read_text().splitlines()]
                 if self.calls.exists() else [])
        return initial, os.waitstatus_to_exitcode(status), calls

    def selector_profiles(self):
        self.profile('gamma', proxy='socks5://u:p@203.0.113.3:1080')
        self.profile('alpha', EXPECTED_EXIT_COUNTRY='NL')
        self.profile('beta', agent='agy', proxy='socks5://u:p@203.0.113.2:1080')

    def test_selector_screen(self):
        self.selector_profiles()
        screen, code, calls = self.pick([b'q'])
        text = screen.decode()
        self.assertLess(text.index('alpha'), text.index('beta'))
        self.assertLess(text.index('beta'), text.index('gamma'))
        self.assertIn('agy', text)
        self.assertIn('NL', text)
        # The first profile is highlighted, and q starts nothing.
        self.assertRegex(text, r'\x1b\[7m[^\n]*alpha')
        self.assertNotRegex(text, r'\x1b\[7m[^\n]*beta')
        self.assertIsNone(self.final_run(calls))

    def test_selector_accepts_one_profile(self):
        self.profile('only', agent='agy', EXPECTED_EXIT_COUNTRY='TR')
        screen, code, calls = self.pick([b'\r'])
        self.assertIn(b'only', screen)
        self.assertIn(b'agy', screen)
        self.assertIn(b'TR', screen)
        self.assertEqual(code, 37)
        self.assertIn('ai-box-only', self.final_run(calls)['argv'])

    def test_selector_accepts_two_profiles(self):
        self.profile('first')
        self.profile('second', agent='agy')
        screen, code, calls = self.pick([b'\x1b[B', b'\r'])
        self.assertIn(b'first', screen)
        self.assertIn(b'second', screen)
        self.assertEqual(code, 37)
        self.assertIn('ai-box-second', self.final_run(calls)['argv'])

    def test_selector_navigation(self):
        self.selector_profiles()
        cases = {
            'arrows': ([b'\x1b[B', b'\x1b[B', b'\x1b[A', b'\r'], 'beta'),
            'ctrl': ([b'\x0e', b'\x0e', b'\x10', b'\x0e', b'\r'], 'gamma'),
            'vi': ([b'j', b'k', b'j', b'\r'], 'beta'),
            'enter-first': ([b'\r'], 'alpha'),
        }
        for label, (keys, expected) in cases.items():
            with self.subTest(label=label):
                _, code, calls = self.pick(keys)
                self.assertEqual(code, 37)
                self.assertIn(f'ai-box-{expected}', self.final_run(calls)['argv'])

    def test_selector_ends_when_terminal_closes(self):
        self.selector_profiles()
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link)], self.env())
        time.sleep(1)
        os.close(fd)
        deadline = time.time() + 5
        while time.time() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                self.assertIsNone(self.final_run(self.read_calls()))
                return
            time.sleep(0.1)
        os.kill(pid, 9)
        os.waitpid(pid, 0)
        self.fail('selector kept running after its terminal closed')

    def read_calls(self):
        return ([json.loads(line) for line in self.calls.read_text().splitlines()]
                if self.calls.exists() else [])

    def test_selector_ignores_unknown_escape_sequences(self):
        self.selector_profiles()
        _, code, calls = self.pick([b'\x1b[1;5A', b'\x1b[3~', b'\r'])
        self.assertEqual(code, 37)
        self.assertIn('ai-box-alpha', self.final_run(calls)['argv'])

    def test_selector_scrolls_when_list_is_taller_than_terminal(self):
        for index in range(8):
            self.profile(f'p{index}', proxy=f'socks5://u:p@203.0.113.{index + 1}:1080')
        self.calls.unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link)], self.env(LINES='6', COLUMNS='60'))
        screen = b''
        deadline = time.time() + 5
        while b'p0' not in screen and time.time() < deadline:
            if select.select([fd], [], [], 0.1)[0]:
                screen += os.read(fd, 65536)
        for key in (b'k', b'\r'):   # wraps from the first to the last profile
            os.write(fd, key)
            time.sleep(0.2)
        deadline = time.time() + 5
        while time.time() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    screen += os.read(fd, 65536)
                except OSError:
                    pass
        self.assertIn('ai-box-p7', self.final_run(self.read_calls())['argv'])
        # Never draws more rows than the terminal has: the frame stays within 6 lines.
        self.assertNotIn(b'\x1b[8A', screen)
        self.assertIn(b'\x1b[3A', screen)

    def test_selector_cancel(self):
        self.selector_profiles()
        for label, key in (('esc', b'\x1b'), ('q', b'q'), ('ctrl-c', b'\x03')):
            with self.subTest(label=label):
                _, code, calls = self.pick([key])
                self.assertNotEqual(code, 37)
                self.assertIsNone(self.final_run(calls))


if __name__ == '__main__':
    unittest.main()
