#!/usr/bin/env python3
"""Public-entry tests: run `ai-box` with a fake `docker` (and `curl`) in PATH."""
import json
import hashlib
import os
from pathlib import Path
import pty
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

ROOT = Path(__file__).resolve().parents[1]
WATCH = ['WORKSPACE_DIR', 'SOCKS5_RESOLVED_IP', 'BOX_HOSTNAME', 'GIT_AUTHOR_NAME',
         'GIT_AUTHOR_EMAIL', 'GIT_COMMITTER_NAME', 'GIT_COMMITTER_EMAIL', 'TZ', 'EXPECTED_TZ', 'BOX_LOCALE',
         'BLOCKED_DOMAINS', 'HOST_PORTS', 'BLOCKED_DOCKER_PORTS', 'AGENT', 'EXPECTED_EXIT_COUNTRY',
         'PROFILE_PROXY_CONFIG', 'DOCKER_BUILDKIT', 'COMPOSE_DOCKER_CLI_BUILD', 'HOST_MCP_PORTS']
FAKE_DOCKER = '''#!/usr/bin/env python3
import json, os, sys, time
argv = sys.argv[1:]
tz_path = os.path.join(os.environ.get('HOST_BRIDGE_DIR', ''), 'timezone')
tz_text = open(tz_path).read() if os.environ.get('HOST_BRIDGE_DIR') and os.path.isfile(tz_path) else None
record = {'argv': argv, 'env': {k: os.environ.get(k) for k in %r}, 'timezone': tz_text}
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
if 'logs' in argv:
    print('Timezone-Detail: configured=Europe/Amsterdam detected=America/Detroit country=US')
    print('Timezone-Detail: password=secret')
if 'up' in argv and os.environ.get('FAKE_UNHEALTHY'):
    sys.exit(1)
if 'ps' in argv: print('gateway-id')
if 'inspect' in argv: print(os.environ.get('FAKE_INSPECT', ''))
if 'image' in argv and 'inspect' in argv:
    if os.environ.get('FAKE_IMAGES') == 'missing' and not any('"build"' in line for line in open(os.environ['CALLS'])): sys.exit(1)
    print('sha256:fake-image')
if 'run' in argv and 'vpn-gateway' in argv:
    print('password=secret https://provider.example/token', file=sys.stderr)
    if 'AI_BOX_DETECT_TZ=1' in argv:
        print('Detected-Timezone: America/Detroit')
        print('Detected-Country: US')
    else:
        print(os.environ['FAKE_CHECK'])
    sys.exit(0)
if 'run' in argv:
    print(os.environ.get('FAKE_AGENT_OUTPUT', ''))
    time.sleep(float(os.environ.get('FAKE_RUN_DELAY', '0')))
if argv[:1] == ['rm'] and os.environ.get('FAKE_RM_ERROR'):
    print(os.environ['FAKE_RM_ERROR'], file=sys.stderr)
    sys.exit(1)
if 'build' in argv and os.environ.get('FAKE_BUILD_STREAM_GATE'):
    print('build step private-password started', flush=True)
    deadline = time.time() + 10
    while not os.path.exists(os.environ['FAKE_BUILD_STREAM_GATE']) and time.time() < deadline:
        time.sleep(0.05)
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
        (self.bin / 'ssh').write_text('#!/bin/sh\n[ "$1" = -G ] || exit 255\nprintf "user agent\\n"\n'
                                      '[ -z "$FAKE_IDENTITY_AGENT" ] || printf "identityagent %s\\n" "$FAKE_IDENTITY_AGENT"\n')
        (self.bin / 'tmux').write_text('''#!/usr/bin/env python3
import json, os, sys
with open(os.environ['CALLS'] + '.tmux', 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\\n')
if sys.argv[1:2] == ['display-message']:
    print(os.environ.get('FAKE_TMUX_STATE', '1\\tbash'))
elif sys.argv[1:2] == ['rename-window'] and sys.argv[-1] == os.environ.get('FAKE_SLOW_TITLE'):
    import time
    time.sleep(0.5)
''')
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
        values = {'AGENT': agent, 'TZ': 'Europe/Amsterdam', 'SOCKS5_PROXY': f"'{proxy}'", **extra}
        values = {k: v for k, v in values.items() if v is not None}
        path = self.profiles / f'{name}.env'
        path.write_text(''.join(f'{k}={v}\n' for k, v in values.items()))
        return path

    def env(self, **extra):
        return {**os.environ, 'PATH': f'{self.bin}:{os.environ["PATH"]}', 'HOME': str(self.home),
                'XDG_CONFIG_HOME': str(self.config), 'XDG_STATE_HOME': str(self.state),
                'GIT_CONFIG_GLOBAL': str(self.tmp / 'gitconfig'), 'DOCKER_GID': '1000',
                'CALLS': str(self.calls), 'EDITOR': str(self.bin / 'editor'), 'VISUAL': '',
                'FAKE_DOH': '', 'TMUX': '', 'TMUX_PANE': '',
                'DISPLAY': '', 'XAUTHORITY': '', 'AI_BOX_X11_DIR': str(self.tmp / 'x11'),
                'AI_BOX_OMARCHY_SKILL': str(self.tmp / 'no-omarchy'),
                'AI_BOX_HOST_SKILLS': str(self.tmp / 'no-host-skills'),
                'SSH_AUTH_SOCK': '', 'FAKE_IDENTITY_AGENT': '', 'TERM': '', 'COLORTERM': '', 'TERM_PROGRAM': '',
                'TERM_PROGRAM_VERSION': '', 'WT_SESSION': '', 'VTE_VERSION': '', **extra}

    def run_box(self, *args, **extra):
        self.calls.unlink(missing_ok=True)
        (self.tmp / 'calls.tmux').unlink(missing_ok=True)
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
                         'SOCKS5: skipped', 'DNS: skipped', 'Country: skipped', 'Timezone: skipped'])
        self.assertNotIn('private', result.stdout + result.stderr)
        self.assertIsNone(self.final_run(calls))

    def test_check_direct_route(self):
        self.profile('work')
        result, calls = self.run_box('--verbose', '--check', 'work', FAKE_CHECK='Configuration: ok\nSOCKS5: ok\nDNS: ok\nTimezone: ok')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), ['Configuration: ok', 'Intermediate: skipped',
                         'SOCKS5: ok', 'DNS: ok', 'Country: skipped', 'Timezone: ok'])
        self.assertNotIn('secret', result.stderr + result.stdout)
        self.assertNotIn('provider.example', result.stderr + result.stdout)
        self.assertFalse(any('up' in c['argv'] or 'agent' in c['argv'] for c in calls))
        _, calls = self.run_box('--check', 'work', FAKE_CHECK='Configuration: ok\nSOCKS5: ok\nDNS: ok\nTimezone: ok')
        self.assertFalse(any('build' in c['argv'] or '--build' in c['argv'] for c in calls))

    def test_check_timezone_failure_is_read_only(self):
        for zone in (None, 'Europe/Amsterdam'):
            path = self.profile('work', TZ=zone)
            original = path.read_bytes()
            detail = f'Timezone-Detail: configured={zone or "unset"} detected=America/Detroit country=US'
            result, calls = self.run_box('--check', 'work', FAKE_CHECK=(
                'Configuration: ok\nSOCKS5: ok\nDNS: ok\nTimezone: failed\n' + detail +
                '\nTimezone-Detail: configured=secret detected=America/Detroit country=US'))
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('Timezone: failed', result.stdout)
            self.assertIn(detail, result.stderr)
            self.assertNotIn('secret', result.stderr + result.stdout)
            self.assertEqual(path.read_bytes(), original)
            env = self.final_run(calls)['env']
            self.assertEqual((env['TZ'], env['EXPECTED_TZ']), (zone or 'UTC', zone or ''))

    def test_detect_timezone(self):
        for key, line in [(b'\n', '#TZ=\n'), (b'y\n', 'TZ=\n'), (b'yes\n', ''), (b'n\n', '#TZ=\n')]:
            path = self.profile('work', agent='agy', TZ=None)
            original = path.read_text() + '# keep\n' + line
            path.write_text(original)
            screen, code, calls = self.pick([key], until=b'[Y/n]', args=('work',))
            self.assertIn(b'Detected exit timezone: America/Detroit (US)', screen)
            if key == b'n\n':
                self.assertEqual(path.read_text(), original)
                self.assertNotEqual(code, 0)
                self.assertFalse(any('up' in c['argv'] or 'agent' in c['argv'] for c in calls))
            else:
                self.assertEqual(code, 37)
                self.assertEqual(path.read_text(), original.removesuffix(line) + 'TZ=America/Detroit\n')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                run = self.final_run(calls)
                self.assertEqual(run['timezone'], 'America/Detroit\n')
                self.assertEqual(run['env']['EXPECTED_TZ'], 'America/Detroit')

    def test_gateway_failure_suggests_check(self):
        self.profile('work')
        result, _ = self.run_box('work', FAKE_UNHEALTHY='yes')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ai-box --check work', result.stderr)
        self.assertIn('detected=America/Detroit country=US', result.stderr)
        self.assertNotIn('secret', result.stderr)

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

    # --- the session's container ----------------------------------------------
    def session_files(self):
        return sorted(path.name for path in (self.state / 'ai-box' / 'sessions').glob('*'))

    def recorded_calls(self):
        return [json.loads(line)['argv'] for line in self.calls.read_text().splitlines()] if self.calls.exists() else []

    def removals(self, calls):
        """Containers named by each `docker stop` and `docker rm`."""
        argvs = [c['argv'] if isinstance(c, dict) else c for c in calls]
        return ([a[3:] for a in argvs if a[:3] == ['stop', '-t', '5']], [a[2:] for a in argvs if a[:2] == ['rm', '-f']])

    def wait_for_container(self, terminal=None):
        """Wait until the session runs its container and return the container's name."""
        deadline = time.time() + 20
        while time.time() < deadline:
            for argv in self.recorded_calls():
                if 'run' in argv:
                    return argv[argv.index('--name') + 1]
            if terminal is None:
                time.sleep(0.05)
            elif select.select([terminal], [], [], 0.05)[0]:
                os.read(terminal, 65536)
        self.fail('the session did not start')

    def start_session(self, **extra):
        """Start a long session on its own terminal; returns (pid, terminal, container name) once it runs."""
        self.calls.unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link), 'work'], self.env(FAKE_RUN_DELAY='30', **extra))
        return pid, fd, self.wait_for_container(fd)

    def test_container_is_named_and_removed_after_a_normal_exit(self):
        self.profile('work', COMPOSE_PROJECT='custom-proj')
        names = set()
        for error in ('', 'Error response from daemon: No such container: x'):
            result, calls = self.run_box('work', FAKE_RM_ERROR=error)
            self.assertEqual(result.returncode, 37, result.stderr)
            argv = self.final_run(calls)['argv']
            name = argv[argv.index('--name') + 1]
            self.assertRegex(name, r'^custom-proj-agent-run-[0-9a-f]{12}$')
            self.assertEqual(self.removals(calls), ([[name]], [[name]]))
            self.assertEqual(self.session_files(), [])
            names.add(name)
        self.assertEqual(len(names), 2)

    def test_closed_terminal_or_sigterm_removes_container_and_bridge(self):
        self.profile('work')
        for how in ('close', 'term'):
            with self.subTest(how=how):
                temp = self.tmp / f'temp-{how}'
                temp.mkdir()
                pid, fd, name = self.start_session(TMPDIR=str(temp))
                self.assertEqual(self.session_files(), [f'{name}.lock'])
                self.assertEqual(len(list(temp.glob('ai-box-host.*'))), 1)
                if how == 'term':
                    os.kill(pid, signal.SIGTERM)
                os.close(fd)
                deadline = time.time() + 10
                while time.time() < deadline and os.waitpid(pid, os.WNOHANG) == (0, 0):
                    time.sleep(0.05)
                self.assertLess(time.time(), deadline, 'ai-box did not exit')
                self.assertEqual(self.removals(self.recorded_calls()), ([[name]], [[name]]))
                self.assertEqual(self.session_files(), [])
                self.assertEqual(list(temp.glob('ai-box-host.*')), [])

    def test_launch_removes_only_containers_of_dead_sessions(self):
        self.profile('work')
        # No terminal of its own: killing a terminal's session leader would hang up the Docker client too.
        session = subprocess.Popen([str(self.link), 'work'], cwd=self.cwd, env=self.env(FAKE_RUN_DELAY='60'),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                   start_new_session=True)
        try:
            name = self.wait_for_container()
            _, calls = self.run_box('work')
            self.assertNotIn([name], self.removals(calls)[1])
            session.kill()
            session.wait()
            # The Docker client outlived ai-box, so someone may still be using this session.
            _, calls = self.run_box('work')
            self.assertNotIn([name], self.removals(calls)[1])
        finally:
            os.killpg(session.pid, signal.SIGKILL)
            session.wait()
        time.sleep(0.2)
        # A failed removal is retried by the next launch.
        _, calls = self.run_box('work', FAKE_RM_ERROR='Cannot connect to the Docker daemon')
        self.assertIn([name], self.removals(calls)[1])
        self.assertIn(f'{name}.lock', self.session_files())
        result, calls = self.run_box('work')
        self.assertTrue(any(name in names for names in self.removals(calls)[0]))
        self.assertIn('abandoned container', result.stderr)
        self.assertEqual(self.session_files(), [])

    # --- creating profiles -------------------------------------------------
    def test_new_profile_from_template(self):
        result, _ = self.run_box('--new', 'work', 'claude')
        self.assertEqual(result.returncode, 0, result.stderr)
        path = self.profiles / 'work.env'
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.profiles.stat().st_mode), 0o700)
        text = path.read_text()
        self.assertIn('\nAGENT=claude\n', '\n' + text)
        self.assertNotIn('PROJECTS_DIR', text)
        self.assertNotIn('HOST_SSH_DIR', text)
        # Defaults are visible but commented out.
        self.assertIn('\n#MOUNTS=~/dev,~/.ssh:/home/agent/.ssh,~/.orca,~/.codex/sessions:ro,~/.cache/ms-playwright:/home/agent/.cache/ms-playwright\n', text)
        self.assertIn('\n#TZ=\n', text)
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
        _, code, calls = self.pick([b'p', b'\r'], until=b'work')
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

    def test_quiet_launch_hides_docker_chatter_and_keeps_agent_stdout_clean(self):
        self.profile('work', EXPECTED_EXIT_COUNTRY='NL')
        result, calls = self.run_box('work', '--flag', 'value with spaces',
                                     FAKE_DOCKER_CHATTER='1', FAKE_AGENT_OUTPUT='{"models":["neon"]}')
        self.assertEqual(result.returncode, 37)
        self.assertNotIn('ordinary Docker output', result.stdout + result.stderr)
        self.assertNotIn('Ready:', result.stdout)
        self.assertEqual(result.stdout.strip(), '{"models":["neon"]}')
        run_argv = self.final_run(calls)['argv']
        self.assertIn('-T', run_argv)

    def test_noninteractive_home_cwd_uses_workspace_fallback_without_mounting_home(self):
        self.profile('work')
        for cwd in (self.home, self.home.parent):
            with self.subTest(cwd=cwd):
                self.cwd = cwd
                result, calls = self.run_box('work', FAKE_AGENT_OUTPUT='ok')
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertEqual(result.stdout.strip(), 'ok')
                run_call = self.final_run(calls)
                self.assertEqual(run_call['env']['WORKSPACE_DIR'], '/workspace')
                mounts = self.run_mounts(run_call)
                self.assertFalse(any(m.startswith(f'{cwd}:') for m in mounts), mounts)

    def test_interactive_home_cwd_is_still_refused(self):
        self.profile('work')
        code, screen, calls = self.run_pty(['work'], cwd=self.home)
        self.assertNotEqual(code, 0)
        self.assertIn('home directory', screen)
        self.assertIsNone(self.final_run(calls))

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
                      self.env(FAKE_AGENT_OUTPUT='agent started', FAKE_RUN_DELAY='0.2', TERM='xterm-256color',
                               COLORTERM='truecolor', WT_SESSION='fixture-session', TERM_PROGRAM=''))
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
        run_argv = self.final_run(self.read_calls())['argv']
        self.assertNotIn('-T', run_argv)
        self.assertEqual(run_argv[-3:], ['claude', '--flag', 'kept'])
        # The host terminal's identity replaces Docker's TERM=xterm, so agents keep 256/truecolor output.
        for value in ('TERM=xterm-256color', 'COLORTERM=truecolor', 'WT_SESSION=fixture-session'):
            self.assertIn(value, run_argv)
        self.assertFalse(any(a.startswith('TERM_PROGRAM=') for a in run_argv))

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

    def test_build_enables_buildkit_and_streams_redacted_progress_live(self):
        self.profile('work', proxy='socks5://private-user:private-password@203.0.113.1:1080')
        # Quiet default launch enables BuildKit without --progress=plain or chatter.
        result, calls = self.run_box('work', FAKE_DOCKER_CHATTER='1')
        self.assertEqual(result.returncode, 37, result.stderr)
        build = [c for c in calls if 'build' in c['argv']][0]
        self.assertEqual(build['env']['DOCKER_BUILDKIT'], '1')
        self.assertEqual(build['env']['COMPOSE_DOCKER_CLI_BUILD'], '1')
        self.assertNotIn('--progress=plain', build['argv'])
        self.assertNotIn('ordinary Docker output', result.stdout + result.stderr)

        # Both --verbose and explicit --build stream live output with --progress=plain and redaction.
        for flags in (('--verbose',), ('--build',), ('--build', '--verbose')):
            with self.subTest(flags=flags):
                gate = self.tmp / f'gate-{"-".join(flags)}'
                gate.unlink(missing_ok=True)
                self.calls.unlink(missing_ok=True)
                proc = subprocess.Popen(
                    [str(self.link), *flags, 'work'],
                    cwd=self.cwd,
                    env=self.env(FAKE_IMAGES='missing', FAKE_BUILD_STREAM_GATE=str(gate),
                                 FAKE_AGENT_OUTPUT='agent-ok'),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                err_buf = b''
                deadline = time.time() + 10
                while time.time() < deadline:
                    if select.select([proc.stderr], [], [], 0.05)[0]:
                        chunk = os.read(proc.stderr.fileno(), 4096)
                        if chunk:
                            err_buf += chunk
                        if b'build step [redacted] started' in err_buf:
                            break
                    if proc.poll() is not None:
                        break
                gate.touch()
                out_rest, err_rest = proc.communicate(timeout=10)
                err_text = (err_buf + err_rest).decode()
                out_text = out_rest.decode()
                self.assertEqual(proc.returncode, 37, err_text)
                self.assertIn('build step [redacted] started', err_buf.decode())
                self.assertNotIn('private-password', err_text + out_text)
                self.assertEqual(out_text.strip(), 'agent-ok')
                build = [c for c in self.read_calls() if 'build' in c['argv']][-1]
                self.assertEqual(build['env']['DOCKER_BUILDKIT'], '1')
                self.assertEqual(build['env']['COMPOSE_DOCKER_CLI_BUILD'], '1')
                self.assertIn('--progress=plain', build['argv'])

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
        self.profile('work', AGENT=None)
        result, calls = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('AGENT', result.stderr)
        self.assertIsNone(self.final_run(calls))
        self.profile('work', AGENT='gemini')
        result, _ = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('AGENT', result.stderr)
        result, _ = self.run_box('absent')
        self.assertNotEqual(result.returncode, 0)

    def run_mounts(self, run_call):
        argv = run_call['argv']
        return [argv[i + 1] for i, arg in enumerate(argv) if arg == '-v' and i + 1 < len(argv)]

    def test_mounts_default_skips_missing_and_maps_existing(self):
        self.profile('work')
        pw_cache = self.home / '.cache' / 'ms-playwright'
        self.assertFalse(pw_cache.exists())
        # ~/dev and ~/.ssh exist in setUp; ~/.orca and ~/.codex/sessions do not.
        # ~/.cache/ms-playwright is auto-created when configured rw in MOUNTS.
        result, calls = self.run_box('work')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertTrue(pw_cache.is_dir())
        mounts = self.run_mounts(self.final_run(calls))
        self.assertIn(f'{self.cwd}:{self.cwd}', mounts)
        self.assertIn(f'{self.home / "dev"}:{self.home / "dev"}:rw', mounts)
        self.assertIn(f'{self.home / ".ssh"}:/home/agent/.ssh:rw', mounts)
        self.assertIn(f'{pw_cache}:/home/agent/.cache/ms-playwright:rw', mounts)
        self.assertFalse(any('.orca' in m or '.codex' in m for m in mounts), mounts)
        # Creating ~/.codex/sessions picks it up as :ro on the next launch.
        (self.home / '.codex' / 'sessions').mkdir(parents=True)
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        self.assertIn(f'{self.home / ".codex/sessions"}:{self.home / ".codex/sessions"}:ro', mounts)

    def test_mounts_custom_empty_dedup_and_validation(self):
        (self.home / 'extra').mkdir()
        self.profile('work', MOUNTS=f"'~/extra:/opt/extra:ro,{self.cwd}:/elsewhere:ro'")
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        self.assertIn(f'{self.home / "extra"}:/opt/extra:ro', mounts)
        # Running inside ~/dev deduplicates container target with WORKSPACE_DIR.
        self.cwd = self.home / 'dev'
        self.profile('work')
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        dev_targets = [m for m in mounts if m.split(':')[1] == str(self.home / 'dev')]
        self.assertEqual(len(dev_targets), 1, mounts)
        # Empty MOUNTS disables extra mounts, keeping only WORKSPACE_DIR and not creating Playwright cache.
        pw_cache = self.home / '.cache' / 'ms-playwright'
        shutil.rmtree(pw_cache, ignore_errors=True)
        self.profile('work', MOUNTS='')
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        self.assertEqual(mounts, [f'{self.cwd}:{self.cwd}'])
        self.assertFalse(pw_cache.exists())
        # Read-only Playwright cache mount does not auto-create the missing host directory.
        self.profile('work', MOUNTS='~/.cache/ms-playwright:/home/agent/.cache/ms-playwright:ro')
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        self.assertEqual(mounts, [f'{self.cwd}:{self.cwd}'])
        self.assertFalse(pw_cache.exists())
        # Shadowed Playwright cache target does not auto-create the missing host directory.
        self.profile('work', MOUNTS='~/extra:/home/agent/.cache/ms-playwright:ro,~/.cache/ms-playwright:/home/agent/.cache/ms-playwright:rw')
        _, calls = self.run_box('work')
        mounts = self.run_mounts(self.final_run(calls))
        self.assertFalse(pw_cache.exists())
        self.assertIn(f'{self.home / "extra"}:/home/agent/.cache/ms-playwright:ro', mounts)
        # Invalid entries fail before Docker.
        for bad in ('~', str(self.home), str(self.home.parent), '/', 'relative/dir',
                    '~/dev:relative/target', '~/dev:rx', '~/dev,,~/extra', '~/dev:/a:rw:extra'):
            with self.subTest(bad=bad):
                self.profile('work', MOUNTS=f"'{bad}'")
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('MOUNTS', result.stderr)
                self.assertIsNone(self.final_run(calls))

    def test_omarchy_skill_is_mounted_read_only_when_the_host_has_it(self):
        self.profile('work', MOUNTS='')
        skill = self.tmp / 'omarchy'
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    skill.mkdir()
                    (skill / 'SKILL.md').write_text('skill')
                result, calls = self.run_box('work', AI_BOX_OMARCHY_SKILL=str(skill))
                self.assertEqual(result.returncode, 37, result.stderr)
                expected = [f'{self.cwd}:{self.cwd}']
                if present:
                    expected.append(f'{skill}:/run/ai-box-skills/omarchy:ro')
                self.assertEqual(self.run_mounts(self.final_run(calls)), expected)

    def test_host_skills_are_mounted_read_only_when_the_host_has_them(self):
        self.profile('work', MOUNTS='')
        skills = self.tmp / 'host-skills'
        for present in (False, True):
            with self.subTest(present=present):
                if present:
                    skills.mkdir()
                result, calls = self.run_box('work', AI_BOX_HOST_SKILLS=str(skills))
                self.assertEqual(result.returncode, 37, result.stderr)
                expected = [f'{self.cwd}:{self.cwd}']
                if present:
                    expected.append(f'{skills}:/run/ai-box-skills/host:ro')
                self.assertEqual(self.run_mounts(self.final_run(calls)), expected)

    def test_removed_mount_settings_are_refused(self):
        for key in ('PROJECTS_DIR', 'HOST_SSH_DIR'):
            with self.subTest(key=key):
                self.profile('work', **{key: '~/dev'})
                result, calls = self.run_box('work')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(key, result.stderr)
                self.assertIn('MOUNTS', result.stderr)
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
            'AGENT=claude\nSOCKS5_PROXY=socks5://u:pa$sword99@203.0.113.1:1080\n')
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

    def test_blocked_docker_ports_are_validated(self):
        self.profile('work', BLOCKED_DOCKER_PORTS='7890,x')
        result, calls = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('BLOCKED_DOCKER_PORTS', result.stderr)
        self.assertIsNone(self.final_run(calls))
        self.profile('work', BLOCKED_DOCKER_PORTS='7890,1080')
        self.assertEqual(self.final_run(self.run_box('work')[1])['env']['BLOCKED_DOCKER_PORTS'], '7890,1080')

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

    def test_invalid_expected_exit_country_is_refused(self):
        for bad in ('UK', 'nl', 'NLD', 'ZZ'):
            with self.subTest(bad=bad):
                self.profile('work', EXPECTED_EXIT_COUNTRY=bad)
                for args in (('work',), ('--check', 'work')):
                    result, calls = self.run_box(*args)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertIn('EXPECTED_EXIT_COUNTRY', result.stderr)
                    self.assertEqual(calls, [])

    def test_shell_runs_bash_with_args_and_supports_picker(self):
        self.profile('work', agent='agy')
        result, calls = self.run_box('--shell', 'work', '-c', 'gh auth status')
        self.assertEqual(result.returncode, 37, result.stderr)
        run_argv = self.final_run(calls)['argv']
        self.assertEqual(run_argv[-4:], ['agent', 'bash', '-c', 'gh auth status'])
        # Without profile in non-TTY: lists profiles and fails with hint.
        no_tty, calls = self.run_box('--shell')
        self.assertNotEqual(no_tty.returncode, 0)
        self.assertIn('work', no_tty.stdout)
        self.assertIsNone(self.final_run(calls))
        # Without profile in TTY: opens picker and launches bash for selected profile.
        self.profile('other', agent='claude', proxy='socks5://u:p@203.0.113.2:1080')
        _, code, calls = self.pick([b'\x1b[B', b'\r'], until=b'work', args=('--shell',))
        self.assertEqual(code, 37)
        run = self.final_run(calls)
        self.assertIn('ai-box-work', run['argv'])
        self.assertEqual(run['argv'][-2:], ['agent', 'bash'])

    def test_leading_modifier_flags_accept_any_order_and_reject_invalid_combos(self):
        self.profile('work')
        for flags in (('--verbose', '--build'), ('--build', '--verbose')):
            with self.subTest(flags=flags):
                result, calls = self.run_box(*flags, 'work', FAKE_DOCKER_CHATTER='1')
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)
                self.assertIn('ordinary Docker output', result.stdout + result.stderr)
        result, calls = self.run_box('--shell', '--verbose', '--build', 'work', '-lc', 'true')
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertEqual(len([c for c in calls if 'build' in c['argv']]), 1)
        self.assertEqual(self.final_run(calls)['argv'][-4:], ['agent', 'bash', '-lc', 'true'])
        for bad in (('--shell', '--down', 'work'), ('--build', '--check', 'work'), ('--verbose',)):
            with self.subTest(bad=bad):
                res, calls = self.run_box(*bad)
                self.assertNotEqual(res.returncode, 0)
                self.assertEqual(calls, [])

    def read_tmux_calls(self):
        path = self.tmp / 'calls.tmux'
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def run_pty(self, args, cwd=None, **extra):
        self.calls.unlink(missing_ok=True)
        (self.tmp / 'calls.tmux').unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(cwd or self.cwd)
            os.execve(str(self.link), [str(self.link), *args], self.env(**extra))
        screen = bytearray()
        deadline = time.time() + 15
        code = None
        while time.time() < deadline:
            if select.select([fd], [], [], 0.1)[0]:
                try:
                    data = os.read(fd, 65536)
                except OSError:
                    data = b''
                if data:
                    screen.extend(data)
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                code = os.waitstatus_to_exitcode(status)
                break
        os.close(fd)
        return code, screen.decode(errors='replace'), self.read_calls()

    def test_tmux_window_title_renames_and_restores_for_agent_and_shell(self):
        self.profile('work')
        code, _, _ = self.run_pty(['work'], TMUX='/tmp/tmux,1,0', TMUX_PANE='%3', FAKE_TMUX_STATE='1\tbash')
        self.assertEqual(code, 37)
        self.assertEqual(self.read_tmux_calls(), [
            ['display-message', '-p', '-t', '%3', '#{automatic-rename}\t#{window_name}'],
            ['show-options', '-wqv', '-t', '%3', 'automatic-rename-format'],
            ['set-window-option', '-t', '%3', 'automatic-rename-format', 'work'],
            ['rename-window', '-t', '%3', '--', 'work'],
            ['set-window-option', '-t', '%3', 'automatic-rename', 'on'],
            ['set-window-option', '-u', '-t', '%3', 'automatic-rename-format'],
            ['rename-window', '-t', '%3', '--', 'bash'],
            ['set-window-option', '-t', '%3', 'automatic-rename', 'on'],
        ])
        code, _, _ = self.run_pty(['--shell', 'work'], TMUX='/tmp/tmux,1,0', TMUX_PANE='%3',
                                  FAKE_TMUX_STATE='0\tcustom')
        self.assertEqual(code, 37)
        self.assertEqual(self.read_tmux_calls(), [
            ['display-message', '-p', '-t', '%3', '#{automatic-rename}\t#{window_name}'],
            ['rename-window', '-t', '%3', '--', 'work (sh)'],
            ['rename-window', '-t', '%3', '--', 'custom'],
            ['set-window-option', '-t', '%3', 'automatic-rename', 'off'],
        ])

    def test_tmux_window_title_restores_on_sigterm(self):
        self.profile('work')
        self.calls.unlink(missing_ok=True)
        (self.tmp / 'calls.tmux').unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link), 'work'],
                      self.env(TMUX='/tmp/tmux,1,0', TMUX_PANE='%7', FAKE_TMUX_STATE='1\tzsh', FAKE_SLOW_TITLE='work'))
        deadline = time.time() + 10
        while time.time() < deadline:
            if any(c[:1] == ['rename-window'] for c in self.read_tmux_calls()):
                break
            if select.select([fd], [], [], 0.05)[0]:
                try:
                    os.read(fd, 65536)
                except OSError:
                    break
        else:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)
            self.fail('tmux rename-window was not called')
        os.kill(pid, 15)  # SIGTERM
        _, status = os.waitpid(pid, 0)
        os.close(fd)
        self.assertNotEqual(os.waitstatus_to_exitcode(status), 0)
        tmux_calls = self.read_tmux_calls()
        self.assertEqual(tmux_calls[-2:], [
            ['rename-window', '-t', '%7', '--', 'zsh'],
            ['set-window-option', '-t', '%7', 'automatic-rename', 'on'],
        ])

    def test_tmux_is_untouched_outside_interactive_sessions(self):
        self.profile('work')
        tmux_env = {'TMUX': '/tmp/tmux,1,0', 'TMUX_PANE': '%3'}
        self.assertEqual(self.run_box('work', **tmux_env)[0].returncode, 37)
        self.assertEqual(self.read_tmux_calls(), [])
        for cmd in (('--check', 'work'), ('--down', 'work'), ('--ports',), ('--default', 'claude', 'work')):
            self.run_box(*cmd, **tmux_env)
            self.assertEqual(self.read_tmux_calls(), [], cmd)
        # Outside tmux, TTY launch makes no tmux calls and still succeeds.
        code, _, _ = self.run_pty(['work'])
        self.assertEqual(code, 37)
        self.assertEqual(self.read_tmux_calls(), [])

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

    def test_host_mcp_ports_reach_the_agent_and_bad_config_stops_the_launch(self):
        self.profile('work')
        self.assertEqual(self.final_run(self.run_box('work')[1])['env']['HOST_MCP_PORTS'], '')
        config = self.config / 'ai-box' / 'host-mcp.json'
        config.write_text('{"telegram": {"port": 8765}, "remnawave": {"unix": "/run/user/1/r.sock"}}')
        self.assertEqual(self.final_run(self.run_box('work')[1])['env']['HOST_MCP_PORTS'], 'telegram=8765')
        config.write_text('{"telegram": {"port": 53}}')
        result, calls = self.run_box('work')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('host-mcp.json', result.stderr)
        self.assertFalse([c for c in calls if c['argv'][-1:] == ['claude']])

    def test_port_bridge_skips_host_mcp_listeners(self):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import asyncio
        import portfwd
        bridge = portfwd.Bridge('gw', self.state / 'skip.json', skip=[8765])
        bridge.docker = lambda *args: '172.18.0.2\n' if args[0] == 'inspect' else 'LISTEN 0 5 127.0.0.1:8765 0.0.0.0:*\n'
        asyncio.run(bridge.poll())
        self.assertEqual((bridge.listeners, bridge.waiting), ({}, {}))

    def test_port_forwarding_leaves_gateway_services_in_the_box(self):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import portfwd
        listening = ''.join(f'LISTEN 0 5 127.0.0.1:{port} 0.0.0.0:*\n' for port in (53, 3000, 5353, 17080))
        self.assertEqual(portfwd.listening_ports(listening), {3000})

    def test_port_bridge_asks_docker_only_when_sockets_change(self):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import asyncio
        import portfwd
        execs, tables = [], [{'a'}, {'a'}, {'a', 'b'}, {'a', 'b'}, OSError('gone'), {'c'}, {'c'}]
        bridge = portfwd.Bridge('gw', self.state / 'changes.json')
        bridge.docker = lambda *args: '172.18.0.2' if args[0] == 'inspect' else execs.append(args) or ''
        bridge.find_gateway_pid = lambda: 1

        def table(pid):
            value = tables.pop(0)
            if isinstance(value, Exception):
                raise value
            return value

        counts = []
        with unittest.mock.patch.object(portfwd, 'listening_sockets', table):
            while tables:
                asyncio.run(bridge.poll())
                counts.append(len(execs))
        self.assertEqual(counts, [1, 1, 2, 2, 3, 4, 4])

    def test_concurrent_port_bridges_do_not_race_or_clobber_state(self):
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        import portfwd

        # Part A: concurrent write_state calls on the same state path must not race on a fixed .tmp name.
        state_dir = self.state / 'ai-box' / 'profiles' / 'race'
        state_path = state_dir / 'ports.json'
        errors = []
        barrier = threading.Barrier(2)

        def writer():
            bridge = portfwd.Bridge('gw', state_path)
            try:
                barrier.wait(timeout=5)
                for _ in range(200):
                    bridge.write_state()
            except BaseException as exc:
                errors.append(exc)

        threads = [threading.Thread(target=writer) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        self.assertEqual(errors, [])
        self.assertEqual(json.loads(state_path.read_text())['container'], 'gw')
        state_path.unlink(missing_ok=True)

        # Part B: multiple bridge processes for the same profile elect one leader and fail over cleanly.
        self.calls.unlink(missing_ok=True)
        env = self.env(FAKE_INSPECT='172.18.0.2', PYTHONPATH=str(ROOT))
        code = 'import sys, portfwd; portfwd.POLL_SECONDS = 0; sys.exit(portfwd.main(sys.argv))'

        def spawn_bridge():
            return subprocess.Popen(
                [sys.executable, '-c', code, 'bridge', '--container', 'gateway-id', '--state', str(state_path)],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )

        def wait_state_pid(expected_pid=None, timeout=5):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if state_path.exists():
                    try:
                        data = json.loads(state_path.read_text())
                        if expected_pid is None or data.get('pid') == expected_pid:
                            return data
                    except (OSError, ValueError):
                        pass
                time.sleep(0.02)
            self.fail(f'timed out waiting for ports.json (expected_pid={expected_pid})')

        procs = []
        try:
            p1, p2 = spawn_bridge(), spawn_bridge()
            procs.extend([p1, p2])
            leader_pid = wait_state_pid()['pid']
            self.assertIn(leader_pid, (p1.pid, p2.pid))
            leader, standby = (p1, p2) if leader_pid == p1.pid else (p2, p1)

            # Neither process crashes and leadership does not flip-flop.
            sample_end = time.monotonic() + 0.4
            while time.monotonic() < sample_end:
                self.assertIsNone(leader.poll())
                self.assertIsNone(standby.poll())
                self.assertEqual(json.loads(state_path.read_text())['pid'], leader_pid)
                time.sleep(0.02)

            # Terminating standby leaves the leader and ports.json intact.
            standby.terminate()
            self.assertEqual(standby.wait(timeout=5), 0)
            self.assertEqual(json.loads(state_path.read_text())['pid'], leader_pid)

            # A new standby waits quietly, then takes over when the leader exits.
            standby2 = spawn_bridge()
            procs.append(standby2)
            time.sleep(0.15)
            self.assertIsNone(standby2.poll())
            self.assertEqual(json.loads(state_path.read_text())['pid'], leader_pid)

            leader.terminate()
            self.assertEqual(leader.wait(timeout=5), 0)
            wait_state_pid(expected_pid=standby2.pid, timeout=3)

            standby2.terminate()
            self.assertEqual(standby2.wait(timeout=5), 0)
            self.assertFalse(state_path.exists())
        finally:
            for p in procs:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        p.kill()
                        p.wait(timeout=5)
                if p.stdout:
                    p.stdout.close()
                if p.stderr:
                    p.stderr.close()

    def test_port_bridge_exits_when_parent_dies(self):
        self.calls.unlink(missing_ok=True)
        state_path = self.state / 'ai-box' / 'profiles' / 'orphan' / 'ports.json'
        parent_script = (
            'import os, subprocess, sys, time\n'
            'p = subprocess.Popen('
            '[sys.executable, sys.argv[1], "bridge", "--container", "gateway-id", '
            '"--state", sys.argv[2], "--parent-pid", str(os.getpid())], '
            'stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, '
            'start_new_session=True)\n'
            'print(p.pid, flush=True)\n'
            'time.sleep(30)\n'
        )
        parent = subprocess.Popen(
            [sys.executable, '-c', parent_script, str(ROOT / 'portfwd.py'), str(state_path)],
            env=self.env(FAKE_INSPECT='172.18.0.2'),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        child_pid = None
        try:
            child_pid = int(parent.stdout.readline().strip())
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if state_path.exists():
                    try:
                        if json.loads(state_path.read_text()).get('pid') == child_pid:
                            break
                    except (OSError, ValueError):
                        pass
                time.sleep(0.02)
            else:
                self.fail('bridge did not write state before parent SIGKILL')

            os.kill(parent.pid, signal.SIGKILL)
            parent.wait(timeout=5)

            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                try:
                    os.kill(child_pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                self.fail(f'bridge child {child_pid} stayed alive after parent SIGKILL')
            self.assertFalse(state_path.exists())
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=5)
            if parent.stdout:
                parent.stdout.close()
            if parent.stderr:
                parent.stderr.close()
            if child_pid is not None:
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def test_port_forwarder_is_isolated_from_terminal_output_and_sigint(self):
        self.profile('work')
        self.calls.unlink(missing_ok=True)
        state_path = self.state / 'ai-box' / 'profiles' / 'work' / 'ports.json'
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link), 'work'],
                      self.env(FAKE_RUN_DELAY='1.5', FAKE_INSPECT='172.18.0.2'))

        screen = bytearray()
        proc2 = None
        bridge_pid = None
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        chunk = os.read(fd, 65536)
                        if chunk:
                            screen.extend(chunk)
                    except OSError:
                        pass
                if b'Ready:' in screen and state_path.exists():
                    try:
                        bridge_pid = json.loads(state_path.read_text()).get('pid')
                        if bridge_pid:
                            break
                    except (OSError, ValueError):
                        pass
            else:
                self.fail('session or port bridge did not start in time')

            self.assertNotEqual(os.getsid(bridge_pid), os.getsid(pid))
            for fd_num in ('0', '1', '2'):
                self.assertEqual(os.readlink(f'/proc/{bridge_pid}/fd/{fd_num}'), '/dev/null')

            # Ctrl+C in the foreground PTY must not terminate the detached bridge.
            os.write(fd, b'\x03')
            time.sleep(0.2)
            os.kill(bridge_pid, 0)
            self.assertTrue(state_path.exists())

            # Concurrent second session on the same profile runs cleanly with no traceback.
            proc2 = subprocess.Popen(
                [str(self.link), 'work'],
                cwd=self.cwd,
                env=self.env(FAKE_RUN_DELAY='1.0', FAKE_INSPECT='172.18.0.2', CALLS=str(self.calls) + '.2'),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )

            pty_code = None
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if select.select([fd], [], [], 0.05)[0]:
                    try:
                        chunk = os.read(fd, 65536)
                        if chunk:
                            screen.extend(chunk)
                    except OSError:
                        pass
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    pty_code = os.waitstatus_to_exitcode(status)
                    break
            else:
                self.fail('first PTY session did not exit')

            out2, err2 = proc2.communicate(timeout=15)
            self.assertEqual(pty_code, 37)
            self.assertEqual(proc2.returncode, 37, err2)
            pty_text = screen.decode(errors='replace')
            self.assertNotIn('Traceback', pty_text + out2 + err2)
            self.assertNotIn('portfwd.py', pty_text + out2 + err2)
            self.assertFalse(state_path.exists())
        finally:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                done, _ = os.waitpid(pid, os.WNOHANG)
                if not done:
                    os.kill(pid, signal.SIGKILL)
                    os.waitpid(pid, 0)
            except ChildProcessError:
                pass
            if proc2 and proc2.poll() is None:
                proc2.kill()
                proc2.wait(timeout=5)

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

    # --- default profiles and Orca wrappers ---------------------------------
    def run_wrapper(self, name, *args, **extra):
        self.calls.unlink(missing_ok=True)
        link = self.tmp / f'link-{name}'
        link.unlink(missing_ok=True)
        link.symlink_to(ROOT / name)
        result = subprocess.run([str(link), *args], cwd=self.cwd, env=self.env(**extra),
                                capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        return result, self.read_calls()

    def test_default_profile_per_agent_and_validation(self):
        self.profile('work', agent='claude')
        self.profile('agy1', agent='agy', proxy='socks5://u:p@203.0.113.2:1080')
        r1, calls1 = self.run_box('--default', 'claude', 'work')
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertEqual(calls1, [])
        r2, calls2 = self.run_box('--default', 'agy', 'agy1')
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(calls2, [])
        defaults_file = self.state / 'ai-box' / 'defaults.json'
        self.assertEqual(stat.S_IMODE(defaults_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(defaults_file.parent.stat().st_mode), 0o700)
        self.assertEqual(json.loads(defaults_file.read_text()), {'claude': 'work', 'agy': 'agy1'})
        # Validation failures: unknown agent, missing profile, mismatched agent.
        for bad_args in (('gemini', 'work'), ('claude', 'missing'), ('agy', 'work'), ('claude', 'agy1')):
            with self.subTest(bad_args=bad_args):
                bad, calls = self.run_box('--default', *bad_args)
                self.assertNotEqual(bad.returncode, 0)
                self.assertEqual(calls, [])

    def test_agent_wrappers_launch_default_and_preserve_args(self):
        self.profile('work', agent='claude')
        self.profile('agy1', agent='agy', proxy='socks5://u:p@203.0.113.2:1080')
        self.profile('agy2', agent='agy', proxy='socks5://u:p@203.0.113.3:1080')
        self.assertEqual(self.run_box('--default', 'claude', 'work')[0].returncode, 0)
        self.assertEqual(self.run_box('--default', 'agy', 'agy1')[0].returncode, 0)

        r_agy, calls_agy = self.run_wrapper('ai-box-agy', '--dangerously-skip-permissions', '--model', 'neon')
        self.assertEqual(r_agy.returncode, 37, r_agy.stderr)
        run_agy = self.final_run(calls_agy)
        self.assertIn('ai-box-agy1', run_agy['argv'])
        self.assertEqual(run_agy['argv'][-4:], ['agy', '--dangerously-skip-permissions', '--model', 'neon'])

        r_cl, calls_cl = self.run_wrapper('ai-box-claude', '--version')
        self.assertEqual(r_cl.returncode, 37, r_cl.stderr)
        run_cl = self.final_run(calls_cl)
        self.assertIn('ai-box-work', run_cl['argv'])
        self.assertEqual(run_cl['argv'][-2:], ['claude', '--version'])

        # Explicit `ai-box PROFILE` stays independent of defaults.
        r_explicit, calls_exp = self.run_box('agy2', '--help')
        self.assertEqual(r_explicit.returncode, 37, r_explicit.stderr)
        self.assertIn('ai-box-agy2', self.final_run(calls_exp)['argv'])

    def test_agent_wrappers_fail_clearly_when_default_missing_or_stale(self):
        result, calls = self.run_wrapper('ai-box-agy', '--version')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ai-box --default', result.stderr)
        self.assertEqual(calls, [])

        self.profile('agy1', agent='agy')
        self.assertEqual(self.run_box('--default', 'agy', 'agy1')[0].returncode, 0)
        # Deleting the profile or changing its AGENT invalidates the default cleanly.
        (self.profiles / 'agy1.env').unlink()
        result, calls = self.run_wrapper('ai-box-agy')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ai-box --default', result.stderr)
        self.assertEqual(calls, [])

        self.profile('agy1', agent='claude')
        result, calls = self.run_wrapper('ai-box-agy')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('ai-box --default', result.stderr)
        self.assertEqual(calls, [])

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
    def pick(self, keys, until=b'gamma', args=(), env=None, full=False):
        """Drive the selector under a pseudo-terminal; return (screen, exit code, calls)."""
        self.calls.unlink(missing_ok=True)
        pid, fd = pty.fork()
        if pid == 0:
            os.chdir(self.cwd)
            os.execve(str(self.link), [str(self.link), *args], self.env(**(env or {})))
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
        deadline = time.time() + 5
        while time.time() < deadline:
            done, status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.05)
        else:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            os.close(fd)
            self.fail('selector process did not exit')
        os.close(fd)
        calls = ([json.loads(line) for line in self.calls.read_text().splitlines()]
                 if self.calls.exists() else [])
        return (screen if full else initial), os.waitstatus_to_exitcode(status), calls

    def selector_profiles(self):
        self.profile('gamma', proxy='socks5://u:p@203.0.113.3:1080')
        self.profile('alpha', EXPECTED_EXIT_COUNTRY='NL')
        self.profile('beta', agent='agy', proxy='socks5://u:p@203.0.113.2:1080')

    def test_selector_screen(self):
        self.selector_profiles()
        self.profile('very-long-profile-name', agent='agy', proxy='socks5://u:p@203.0.113.4:1080')
        self.assertEqual(self.run_box('--default', 'claude', 'alpha')[0].returncode, 0)
        self.assertEqual(self.run_box('--default', 'agy', 'beta')[0].returncode, 0)
        screen, code, calls = self.pick([b'q'])
        text = screen.decode()
        self.assertTrue(screen.startswith(b'\x1b[?25l'), screen)
        self.assertFalse(screen.endswith(b'\r\n'), screen)
        self.assertLess(text.index('alpha'), text.index('beta'))
        self.assertLess(text.index('beta'), text.index('gamma'))
        self.assertIn('agy', text)
        self.assertIn('NL', text)
        self.assertNotIn('\x1b[7m', text)
        rows = [line for line in text.split('\r\n') if any(n in line for n in ('alpha', 'beta', 'gamma', 'very-long-profile-name'))]
        self.assertEqual(len(rows), 4, rows)
        clean_rows = []
        for row in rows:
            plain = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', row).strip('\r')
            self.assertFalse(plain.startswith('>'), plain)
            clean_rows.append(plain)
        # Uniform width across all rows, matching min(max(len(title), longest + 2), cols).
        self.assertEqual(len({len(r) for r in clean_rows}), 1, clean_rows)
        self.assertEqual(len(clean_rows[0]), 80, clean_rows)
        # The first profile is highlighted with blue background + bright white text, and [default] markers appear.
        self.assertRegex(rows[0], r'\x1b\[44;97m[^\n]*alpha[^\n]*\[default\][^\n]*\x1b\[0m')
        self.assertIn('[default]', rows[1])
        self.assertNotIn('[default]', rows[2])
        self.assertNotIn('\x1b[44;97m', rows[1])
        self.assertIsNone(self.final_run(calls))

    def test_selector_shell_and_default_hotkeys(self):
        self.selector_profiles()
        _, code, calls = self.pick([b'j', b's'])
        self.assertEqual(code, 37)
        run = self.final_run(calls)
        self.assertIn('ai-box-beta', run['argv'])
        self.assertEqual(run['argv'][-2:], ['agent', 'bash'])

        _, code, calls = self.pick([b'j', b'd'])
        self.assertEqual(code, 0)
        self.assertEqual(calls, [])
        defaults = json.loads((self.state / 'ai-box' / 'defaults.json').read_text())
        self.assertEqual(defaults.get('agy'), 'beta')
        # Non-TTY listing also shows [default].
        listed, _ = self.run_box()
        self.assertIn('[default]', listed.stdout)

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
        # Never draws more rows than the terminal has: wrapped 2-line title leaves 3 visible rows (max 2A).
        self.assertNotIn(b'\x1b[8A', screen)
        self.assertNotIn(b'\x1b[3A', screen)
        self.assertIn(b'\x1b[2A', screen)

    def test_selector_highlight_width_wide_narrow_and_other_menus(self):
        main_title = 'Select a profile (↑/↓, Ctrl+P/N, j/k; Enter starts, s shell, p proxies, d default, Esc/q cancels)'
        shell_title = 'Select a profile for shell (↑/↓, Ctrl+P/N, j/k; Enter starts bash, Esc/q cancels)'
        self.selector_profiles()
        self.assertEqual(self.run_box('--default', 'claude', 'alpha')[0].returncode, 0)

        # Wide terminal: bar width matches title width when title is wider than any row.
        for args, title in (((), main_title), (('--shell',), shell_title)):
            with self.subTest(args=args):
                screen, code, _ = self.pick([b'q'], args=args, env={'COLUMNS': '120', 'LINES': '24'})
                self.assertEqual(code, 1)
                rows = [line for line in screen.decode().split('\r\n')
                        if any(n in line for n in ('alpha', 'beta', 'gamma'))]
                self.assertEqual(len(rows), 3, rows)
                match = re.search(r'\x1b\[44;97m([^\x1b]+)\x1b\[0m', rows[0])
                self.assertIsNotNone(match, rows[0])
                self.assertTrue(match.group(1).startswith(' ') and match.group(1).endswith(' '), repr(match.group(1)))
                plain = [re.sub(r'\x1b\[\??[0-9;]*[A-Za-z]', '', r).strip('\r') for r in rows]
                self.assertEqual({len(r) for r in plain}, {len(title)}, plain)

        # Wide terminal where longest row + 2 exceeds the title length.
        long_name = 'x' * 75
        self.profile(long_name, proxy='socks5://u:p@203.0.113.4:1080')
        screen, code, _ = self.pick([b'q'], until=long_name.encode(), args=('--shell',),
                                    env={'COLUMNS': '120', 'LINES': '24'})
        self.assertEqual(code, 1)
        rows = [line for line in screen.decode().split('\r\n')
                if any(n in line for n in ('alpha', 'beta', 'gamma', long_name))]
        plain = [re.sub(r'\x1b\[\??[0-9;]*[A-Za-z]', '', r).strip('\r') for r in rows]
        self.assertEqual(len(plain), 4, plain)
        # Longest formatted row (alpha: 75-char name col + "  claude  NL  [default]") is 98 chars -> bar width 100 > 83.
        self.assertEqual({len(r) for r in plain}, {100}, plain)

        # Narrow/mobile terminal: wrapped title (ceil(97 / 35) = 3 lines) leaves 10 - 3 - 1 = 6 single-line rows.
        for env_file in self.profiles.glob('*.env'):
            env_file.unlink()
        for index in range(8):
            self.profile(f'p{index}', proxy=f'socks5://u:p@203.0.113.{index + 1}:1080')
        screen, code, _ = self.pick([b'j', b'q'], until=b'p5', full=True, env={'COLUMNS': '35', 'LINES': '10'})
        self.assertEqual(code, 1)
        text = screen.decode()
        first_frame = text.split('\x1b[5A')[0]
        rows = [line for line in first_frame.split('\r\n') if re.search(r'\bp[0-7]\b', line)]
        self.assertEqual(len(rows), 6, rows)
        for row in rows:
            plain = re.sub(r'\x1b\[\??[0-9;]*[A-Za-z]', '', row).strip('\r')
            self.assertEqual(len(plain), 35, repr(plain))
            self.assertTrue(plain.startswith(' ') and plain.endswith(' '), repr(plain))
        self.assertIn(b'\x1b[5A', screen)
        self.assertNotIn(b'\x1b[6A', screen)
        self.assertNotIn(b'\x1b[7A', screen)

    def test_selector_cursor_hide_parking_and_restore(self):
        self.selector_profiles()

        screen, code, calls = self.pick([b'q'], full=True)
        self.assertEqual(code, 1)
        self.assertEqual(calls, [])
        self.assertTrue(screen.startswith(b'\x1b[?25l'), screen)
        self.assertNotIn(b'\r\n\x1b[2A', screen)
        self.assertTrue(screen.endswith(b'\r\x1b[2A\x1b[2B\r\n\x1b[?25h'), screen)

        screen, code, _ = self.pick([b'j', b'q'], full=True)
        self.assertEqual(code, 1)
        self.assertTrue(screen.endswith(b'\r\x1b[1A\x1b[1B\r\n\x1b[?25h'), screen)

        screen, code, calls = self.pick([b'j', b'j', b'\r'], full=True)
        self.assertEqual(code, 37)
        self.assertIn('ai-box-gamma', self.final_run(calls)['argv'])
        self.assertIn(b'\x1b[0m\r\r\n\x1b[?25h\rChecking proxy', screen)
        self.assertNotIn(b'\x1b[0B', screen)

        for env_file in self.profiles.glob('*.env'):
            env_file.unlink()
        self.profile('only')
        screen, code, _ = self.pick([b'q'], until=b'only', full=True)
        self.assertEqual(code, 1)
        self.assertTrue(screen.startswith(b'\x1b[?25l'), screen)
        self.assertNotIn(b'\x1b[0A', screen)
        self.assertNotIn(b'\x1b[0B', screen)
        self.assertTrue(screen.endswith(b'\r\r\n\x1b[?25h'), screen)

    def test_compose_run_uses_progress_quiet_unless_verbose(self):
        self.profile('work')
        for label, runner in (
            ('non-tty', lambda: self.run_box('work')[1]),
            ('shell', lambda: self.run_box('--shell', 'work')[1]),
            ('tty', lambda: self.run_pty(['work'])[2]),
        ):
            with self.subTest(mode=label):
                argv = self.final_run(runner())['argv']
                self.assertEqual(argv[argv.index('run') - 1], '--progress=quiet', argv)
        for flags in (('--verbose', 'work'), ('--verbose', '--shell', 'work')):
            with self.subTest(flags=flags):
                _, calls = self.run_box(*flags)
                self.assertNotIn('--progress=quiet', self.final_run(calls)['argv'])

    def test_ssh_agent_forwarding(self):
        ssh_dir = self.home / '.ssh'
        ssh_dir.mkdir(parents=True, exist_ok=True)
        outside = self.tmp / 'agent'
        outside.mkdir()

        def bind_socket(path):
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(path))
            self.addCleanup(sock.close)
            return path

        inside = bind_socket(ssh_dir / 'agent.sock')
        self.profile('work', MOUNTS='~/.ssh:/home/agent/.ssh')
        result, calls = self.run_box('work', SSH_AUTH_SOCK=str(inside))
        self.assertEqual(result.returncode, 37, result.stderr)
        run = self.final_run(calls)
        self.assertIn('SSH_AUTH_SOCK=/home/agent/.ssh/agent.sock', run['argv'])
        self.assertNotIn(f'{inside}:/run/ai-box-ssh-agent.sock', self.run_mounts(run))

        loose = bind_socket(outside / 'agent.1')
        self.profile('work', MOUNTS='~/.ssh:/home/agent/.ssh:ro')
        result, calls = self.run_box('work', SSH_AUTH_SOCK=str(loose))
        self.assertEqual(result.returncode, 37, result.stderr)
        run = self.final_run(calls)
        self.assertIn(f'{loose}:/run/ai-box-ssh-agent.sock', self.run_mounts(run))
        self.assertIn('SSH_AUTH_SOCK=/run/ai-box-ssh-agent.sock', run['argv'])

        (outside / 'plain').write_text('not a socket')
        for value in ('', str(outside / 'missing'), str(outside / 'plain')):
            with self.subTest(sock=value):
                result, calls = self.run_box('work', SSH_AUTH_SOCK=value)
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertFalse(any('SSH_AUTH_SOCK' in a for a in self.final_run(calls)['argv']))

        # Without SSH_AUTH_SOCK, the IdentityAgent socket from the host SSH config is forwarded instead.
        self.profile('work', MOUNTS='~/.ssh:/home/agent/.ssh')
        result, calls = self.run_box('work', SSH_AUTH_SOCK='', FAKE_IDENTITY_AGENT=str(inside))
        self.assertEqual(result.returncode, 37, result.stderr)
        self.assertIn('SSH_AUTH_SOCK=/home/agent/.ssh/agent.sock', self.final_run(calls)['argv'])
        for value in ('none', 'SSH_AUTH_SOCK', str(outside / 'plain')):
            with self.subTest(identity_agent=value):
                result, calls = self.run_box('work', SSH_AUTH_SOCK='', FAKE_IDENTITY_AGENT=value)
                self.assertEqual(result.returncode, 37, result.stderr)
                self.assertFalse(any('SSH_AUTH_SOCK' in a for a in self.final_run(calls)['argv']))

    def test_x11_clipboard_forwarding(self):
        self.profile('work')
        x11_dir = self.tmp / 'x11'
        x11_dir.mkdir()

        def bind_socket(name):
            path = x11_dir / name
            sock = socket.socket(socket.AF_UNIX)
            sock.bind(str(path))
            self.addCleanup(sock.close)
            return path

        x0 = bind_socket('X0')
        result, calls = self.run_box('work', DISPLAY=':0')
        self.assertEqual(result.returncode, 37, result.stderr)
        argv = self.final_run(calls)['argv']
        self.assertIn(f'{x0}:/tmp/.X11-unix/X0', self.run_mounts(self.final_run(calls)))
        self.assertIn('DISPLAY=:0', argv)
        self.assertNotIn('XAUTHORITY=/run/ai-box-xauthority', argv)

        x1 = bind_socket('X1')
        xauth = self.tmp / 'Xauthority'
        xauth.write_text('cookie')
        result, calls = self.run_box('work', DISPLAY=':1.0', XAUTHORITY=str(xauth))
        self.assertEqual(result.returncode, 37, result.stderr)
        run = self.final_run(calls)
        argv = run['argv']
        mounts = self.run_mounts(run)
        self.assertIn(f'{x1}:/tmp/.X11-unix/X1', mounts)
        self.assertIn(f'{xauth}:/run/ai-box-xauthority:ro', mounts)
        self.assertIn('DISPLAY=:1.0', argv)
        self.assertIn('XAUTHORITY=/run/ai-box-xauthority', argv)

        (x11_dir / 'X2').write_text('not a socket')
        for label, extra in (
            ('remote-display', {'DISPLAY': 'localhost:10.0'}),
            ('missing-socket', {'DISPLAY': ':9'}),
            ('non-socket-file', {'DISPLAY': ':2'}),
            ('empty-display', {'DISPLAY': ''}),
        ):
            with self.subTest(label=label):
                result, calls = self.run_box('work', **extra)
                self.assertEqual(result.returncode, 37, result.stderr)
                run = self.final_run(calls)
                self.assertFalse(any('/tmp/.X11-unix' in m for m in self.run_mounts(run)), run['argv'])
                self.assertFalse(any(a.startswith('DISPLAY=') for a in run['argv']), run['argv'])

    def test_missing_or_invalid_timezone_stops_before_docker(self):
        for zone in (None, '', '/etc/passwd', '../UTC', 'Europe/Unknown', 'zone.tab', 'A B'):
            self.profile('work', TZ=zone)
            result, calls = self.run_box('work', TZ='Europe/Berlin')
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('TZ', result.stderr)
            if not zone:
                self.assertIn('ai-box work', result.stderr)
            self.assertFalse(calls)

    def test_timezone_file_written_for_agent(self):
        self.profile('work')
        self.assertEqual(self.final_run(self.run_box('work')[1])['timezone'], 'Europe/Amsterdam\n')
        self.profile('work', TZ='America/New_York')
        self.assertEqual(self.final_run(self.run_box('work')[1])['timezone'], 'America/New_York\n')

    def test_selector_cancel(self):
        self.selector_profiles()
        for label, key in (('esc', b'\x1b'), ('q', b'q'), ('ctrl-c', b'\x03')):
            with self.subTest(label=label):
                _, code, calls = self.pick([key])
                self.assertNotEqual(code, 37)
                self.assertIsNone(self.final_run(calls))


if __name__ == '__main__':
    unittest.main()
