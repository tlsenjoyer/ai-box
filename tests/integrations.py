#!/usr/bin/env python3
"""Offline checks at host transport and session-import command boundaries."""
import json
import os
import re
from pathlib import Path
import socket
import struct
import subprocess
import tempfile
import time
import threading
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]


class Integrations(unittest.TestCase):
    def hyprland_bridge(self, tmp):
        window = dict(address='0xabc', stableId='12', pid=42, mapped=True, visible=True, hidden=False,
                      title='Probe', at=[10, 20], size=[100, 200], workspace=dict(id=1, name='1'),
                      **{'class': 'Demo'})
        for name, script in {
            'orca-ide': '''case "$2" in
                list-windows) if test -f duplicates; then cat duplicates; exit 0; fi
                if test "$4" = Native || test "$4" = pid:42; then
                    echo '{"ok":true,"result":{"app":{"pid":42},"windows":[{"index":0,"id":"23","title":"Probe"}]}}'
                    exit 0
                fi
                echo '{"ok":false,"error":{"code":"app_not_found"}}'; exit 1;;
                get-app-state) if test -f failed; then
                    echo '{"ok":true,"result":{"snapshot":{"app":{"pid":42},"window":{"title":"Probe"},"treeText":"button"},"screenshot":null,"screenshotStatus":{"state":"failed"}}}'
                    exit 0
                fi
                echo '{"ok":false,"error":{"code":"window_not_found"}}'; exit 1;;
                list-apps) echo '{"ok":true,"result":{"apps":[{"name":"Native","pid":77}]}}';;
                click|type-text|press-key|hotkey|scroll) echo native >> actions; echo native;;
                *) echo '{"id":"test","ok":false,"error":{"code":"app_not_found"}}'; exit 1;;
            esac''',
            'hyprctl': '''case "$2" in
                clients) cat clients;;
                monitors) cat monitors;;
                activewindow) cat active;;
                binds) cat binds;;
                cursorpos) echo '{"x":15,"y":26}';;
                *) echo "$*" >> actions; echo ok;;
            esac''',
            'grim': 'echo grim >> captures; printf PNG > "$5"',
            'wtype': 'if test "$3" = -; then cat >> actions; else echo "wtype $*" >> actions; fi',
        }.items():
            (tmp / name).write_text(f'#!/bin/sh\ncd {tmp}\n{script}\n')
            (tmp / name).chmod(0o755)
        (tmp / 'clients').write_text(json.dumps([window]))
        (tmp / 'active').write_text(json.dumps(window))
        (tmp / 'binds').write_text(json.dumps([
            dict(modmask=8, key='W', non_consuming=False, description='Close window'),
            dict(modmask=8, key='SLASH', non_consuming=False, description=''),
            dict(modmask=0, key='Escape', non_consuming=True, description='Cancel')]))
        (tmp / 'monitors').write_text(json.dumps([dict(activeWorkspace=dict(id=1, name='1'),
                                                       specialWorkspace=dict(id=0, name=''))]))
        run = self.bridge(tmp, HYPRLAND_INSTANCE_SIGNATURE='test', WAYLAND_DISPLAY=str(tmp / 'wayland'),
                          AI_BOX_ORCA=str(tmp / 'orca-ide'), ORCA_ENVIRONMENT='', ORCA_PAIRING_CODE='')

        def computer(*args):
            result = run('orca', 'computer', *args, '--json')
            self.assertEqual(result.returncode, 0, (result.stderr, result.stdout))
            return json.loads(result.stdout)['result']
        return run, window, computer

    def test_hyprland_computer(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)

            apps = computer('list-apps')['apps']
            self.assertEqual([app['pid'] for app in apps], [77, 42])
            self.assertEqual(computer('list-windows', '--app', 'Demo')['windows'][0]['id'], 'hypr-12')
            state = computer('get-app-state', '--app', 'pid:42')
            path = Path(state['screenshot']['path'])
            self.assertEqual(path.parent, tmp / 'files')
            self.assertEqual(path.read_bytes(), b'PNG')
            self.assertEqual(list((tmp / 'files').iterdir()), [path])
            (tmp / 'failed').touch()
            state = computer('get-app-state', '--app', 'pid:42')
            self.assertEqual(state['snapshot']['treeText'], 'button')
            self.assertEqual(state['screenshotStatus']['state'], 'captured')
            actions = tmp / 'actions'
            click = ('click', '--app', 'Demo', '--x', '5', '--y', '6', '--no-screenshot')
            computer(*click)
            # The click, then a pointer move that makes Hyprland deliver its button events.
            self.assertEqual(re.findall(r'send_shortcut|cursor\.move\(\{x=\d+,y=\d+', actions.read_text()),
                             ['cursor.move({x=15,y=26', 'send_shortcut', 'cursor.move({x=14,y=26',
                              'cursor.move({x=15,y=26'])
            typed = run('orca', 'computer', 'type-text', '--app', 'Demo', '--text-stdin', '--json',
                        data=b'hello')
            self.assertEqual(typed.returncode, 0, typed.stdout)
            self.assertTrue(actions.read_text().endswith('hello'))
            before = actions.read_bytes()
            (tmp / 'clients').write_text(json.dumps([window, dict(window, stableId='13')]))
            self.assertNotEqual(run('orca', 'computer', *click, '--window-index', '0').returncode, 0)
            self.assertEqual(actions.read_bytes(), before)
            (tmp / 'clients').write_text(json.dumps([window]))
            bad = run('orca', 'computer', *click, '--window-index', 'bad', '--json')
            self.assertFalse(json.loads(bad.stdout)['ok'])
            (tmp / 'active').write_text('{}')
            refused = run('orca', 'computer', *click)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(refused.stdout, b'')
            self.assertIn(b'not focused', refused.stderr)
            refused = run('orca', 'computer', *click, '--json')
            self.assertFalse(json.loads(refused.stdout)['ok'])
            self.assertEqual(actions.read_bytes(), before)
            for args in (['click', '--app', 'Demo', '--element-index', '1'], [*click, '--environment', 'remote']):
                self.assertEqual(run('orca', 'computer', *args).stdout, b'native\n')

    def test_hyprland_keys(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            actions = tmp / 'actions'
            target = ('--app', 'Demo', '--window-id', 'hypr-12', '--no-screenshot')
            for command, key, sent in (('press-key', 'Return', '-k Return'), ('press-key', 'PageDown', '-k Page_Down'),
                                       ('press-key', 'Escape', '-k Escape'), ('press-key', '/', '-k U002F'),
                                       ('hotkey', 'CmdOrCtrl+A', '-M ctrl -k U0061 -m ctrl'),
                                       ('hotkey', 'Ctrl+Shift+/', '-M shift -M ctrl -k U003F -m shift -m ctrl')):
                actions.unlink(missing_ok=True)
                self.assertEqual(computer(command, *target, '--key', key)['action']['actionName'], command)
                self.assertEqual(actions.read_text(), f'wtype {sent}\n')
            actions.unlink()
            for command, key, reason in (('hotkey', 'Alt+W', 'Close window'), ('hotkey', 'Alt+/', 'keybinding'),
                                         ('hotkey', 'Ctrl+Q', 'system shortcut'), ('hotkey', 'A', 'modifiers'),
                                         ('press-key', 'Ctrl+A', 'single key'), ('press-key', 'Bogus', 'Unknown key'),
                                         ('hotkey', 'Hyper+A', 'Unknown modifier')):
                refused = run('orca', 'computer', command, *target, '--key', key, '--json')
                self.assertIn(reason, json.loads(refused.stdout)['error']['message'])
            self.assertFalse(actions.exists())
            computer('hotkey', *target, '--key', 'Alt+W', '--allow-system-shortcut')
            self.assertEqual(actions.read_text(), 'wtype -M alt -k U0077 -m alt\n')
            # Orca presses keys in the background in windows it sees; hotkeys it cannot send.
            native = ('--app', 'Native', '--no-screenshot')
            self.assertEqual(run('orca', 'computer', 'press-key', *native, '--key', 'Return').stdout, b'native\n')
            self.assertEqual(computer('hotkey', *native, '--key', 'Ctrl+A')['action']['path'], 'foreground')
            (tmp / 'active').write_text('{}')
            before = actions.read_bytes()
            refused = run('orca', 'computer', 'press-key', *target, '--key', 'Return', '--json')
            self.assertIn('not focused', json.loads(refused.stdout)['error']['message'])
            self.assertEqual(actions.read_bytes(), before)

    def test_hyprland_typing_avoids_control_key_codes(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            text = 'Привет, как дела? <title>"Да"</title>\nabcdefghijklmnopqrstuvwxyz'
            (tmp / 'wtype').write_text(f'#!/bin/sh\ncd {tmp}\necho "$*" >> runs\ncat > "chunk$(wc -l < runs)"\n')
            computer('type-text', '--app', 'Demo', '--text', text, '--no-screenshot')
            runs = (tmp / 'runs').read_text().splitlines()
            self.assertEqual(set(runs), {'-p F24 -'})
            chunks = [(tmp / f'chunk{n}').read_text() for n in range(1, len(runs) + 1)]
            self.assertEqual(''.join(chunks), text)
            self.assertLessEqual(max(len(set(chunk)) for chunk in chunks), 12)
            # Another window takes the focus while the first part is typed.
            (tmp / 'wtype').write_text(f'#!/bin/sh\ncd {tmp}\necho late >> late\ncat > /dev/null\necho "{{}}" > active\n')
            stopped = run('orca', 'computer', 'type-text', '--app', 'Demo', '--text', text, '--json')
            self.assertIn('Focus changed after', json.loads(stopped.stdout)['error']['message'])
            self.assertEqual((tmp / 'late').read_text(), 'late\n')

    def test_hyprland_scroll(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            listener = socket.socket(socket.AF_UNIX)
            self.addCleanup(listener.close)
            listener.bind(str(tmp / 'wayland'))
            listener.listen()
            listener.settimeout(10)
            interface = b'zwlr_virtual_pointer_manager_v1\0'
            axes = []

            def compositor():
                for _ in range(2):
                    conn, _ = listener.accept()
                    with conn, conn.makefile('rb') as stream:
                        while header := stream.read(8):
                            target, opcode, size = struct.unpack('=IHH', header)
                            body = stream.read(size - 8)
                            if (target, opcode) == (1, 1):
                                event = struct.pack('=II', 7, len(interface)) + interface + struct.pack('=I', 2)
                                conn.sendall(struct.pack('=IHH', 2, 0, 8 + len(event)) + event)
                            elif (target, opcode) == (1, 0):
                                conn.sendall(struct.pack('=4sHHI', body, 0, 12, 0))
                            elif (target, opcode) == (5, 7):
                                axes.append(struct.unpack('=IIii', body)[1:])

            server = threading.Thread(target=compositor, daemon=True)
            server.start()
            scroll = ('scroll', '--app', 'Demo', '--window-id', 'hypr-12', '--x', '5', '--y', '6', '--no-screenshot')
            computer(*scroll, '--direction', 'down', '--pages', '2')
            computer(*scroll, '--direction', 'left', '--pages', '0.5')
            server.join(10)
            # Two pages of a 200-pixel-high window are two wheel notches; the smallest scroll is one.
            self.assertEqual(axes, [(0, 15 * 256, 1)] * 2 + [(1, -15 * 256, -1)])
            for extra, reason in ((('--pages', '0'), '--pages'), (('--x', '500'), 'outside')):
                refused = run('orca', 'computer', *scroll, '--direction', 'down', *extra, '--json')
                self.assertIn(reason, json.loads(refused.stdout)['error']['message'])
            native = run('orca', 'computer', 'scroll', '--app', 'Native', '--x', '5', '--y', '6', '--direction', 'down')
            self.assertEqual(native.stdout, b'native\n')

    def test_hyprland_screenshot_needs_shown_workspace(self):
        # Hyprland reports windows on hidden workspaces as visible; grim would copy another window.
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            captures = tmp / 'captures'
            for monitor in (dict(activeWorkspace=dict(id=2, name='2'), specialWorkspace=dict(id=0, name='')),
                            dict(activeWorkspace=dict(id=1, name='1'),
                                 specialWorkspace=dict(id=-98, name='special:console'))):
                (tmp / 'monitors').write_text(json.dumps([monitor]))
                self.assertTrue(computer('list-windows', '--app', 'Demo')['windows'][0]['isOffscreen'])
                hidden = run('orca', 'computer', 'get-app-state', '--app', 'Demo', '--json')
                self.assertIn('not on screen', json.loads(hidden.stdout)['error']['message'])
                (tmp / 'failed').touch()
                state = computer('get-app-state', '--app', 'pid:42')
                self.assertEqual(state['snapshot']['treeText'], 'button')
                self.assertEqual(state['screenshotStatus']['state'], 'failed')
                (tmp / 'failed').unlink()
                self.assertFalse(captures.exists())
            (tmp / 'clients').write_text(json.dumps([dict(window, workspace=dict(id=-98, name='special:console'))]))
            state = computer('get-app-state', '--app', 'Demo')
            self.assertEqual(state['screenshotStatus']['state'], 'captured')

    def test_hyprland_id_with_observation_flags(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            state = computer('get-app-state', '--app', 'Demo', '--window-id', 'hypr-12', '--max-elements', '5',
                             '--query', 'x', '--full-tree', '--screenshot-scale', '1',
                             '--screenshot-max-edge', '800', '--screenshot-format', 'jpeg')
            self.assertEqual(state['screenshotStatus']['state'], 'captured')
            bad = run('orca', 'computer', 'get-app-state', '--app', 'Demo', '--window-id', 'hypr-12',
                      '--element-index', '3', '--json')
            error = json.loads(bad.stdout)['error']
            self.assertIn('--element-index', error['message'])
            self.assertIn('Hyprland', error['message'])

    def test_native_window_identity(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            run, window, computer = self.hyprland_bridge(tmp)
            (tmp / 'clients').write_text(json.dumps([dict(window, stableId='13', title='Other'), window]))
            (tmp / 'failed').touch()
            self.assertEqual([w['id'] for w in computer('list-windows', '--app', 'Native')['windows']], ['23', 'hypr-13'])
            state = computer('get-app-state', '--app', 'Native', '--window-id', '23')
            self.assertEqual(state['snapshot']['treeText'], 'button')
            computer('type-text', '--app', 'Native', '--window-index', '0', '--text', 'target')
            (tmp / 'grim').write_text('#!/bin/sh\nexit 1\n')
            state = computer('get-app-state', '--app', 'Native', '--window-id', '23')
            self.assertEqual(state['snapshot']['treeText'], 'button')
            self.assertEqual(state['screenshotStatus']['state'], 'failed')
            (tmp / 'clients').write_text(json.dumps([window, dict(window, stableId='13')]))
            self.assertEqual([w['id'] for w in computer('list-windows', '--app', 'Native')['windows']], ['23', 'hypr-12', 'hypr-13'])
            (tmp / 'clients').write_text(json.dumps([window]))
            duplicates = [dict(index=i, id=str(i), title='Probe') for i in range(2)]
            (tmp / 'duplicates').write_text(json.dumps(dict(ok=True, result=dict(app=dict(pid=42), windows=duplicates))))
            bad = run('orca', 'computer', 'type-text', '--app', 'Native', '--window-index', '0', '--text', 'x')
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual((tmp / 'actions').read_text(), 'target')

    def bridge(self, tmp, release='test', **env):
        path = tmp / 'control.sock'
        linux = ('import runpy,sys,os; '
                 f'os.uname=lambda: os.uname_result(("Linux","test","{release}","test","x86_64")); '
                 'sys.argv=sys.argv[1:]; runpy.run_path(sys.argv[0],run_name="__main__")')
        server = subprocess.Popen(['python3', '-c', linux, str(ROOT / 'host-bridge.py'), '--serve', str(path)],
                                  env={**os.environ, 'PATH': f'{tmp}:' + os.environ['PATH'], **env})
        self.addCleanup(server.wait, timeout=5)
        self.addCleanup(server.terminate)
        for _ in range(100):
            if path.exists():
                break
            time.sleep(.01)

        def run(tool, *args, data=b''):
            return subprocess.run(['python3', '-c',
                                   'import runpy,sys; sys.exit(runpy.run_path(sys.argv[1])["client"]('
                                   'sys.argv[2], sys.argv[3], sys.argv[4:]))',
                                   str(ROOT / 'host-bridge.py'), str(path), tool, *args],
                                  input=data, capture_output=True, timeout=5)
        return run

    def test_wayland_clipboard(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            for name, script in [('wl-copy', f'cat > {tmp}/text'),
                                 ('wl-paste', f'case "$*" in *--list-types*) echo image/png;; '
                                              f'*image/png*) printf "PNG\\000";; *) cat {tmp}/text;; esac')]:
                (tmp / name).write_text('#!/bin/sh\n' + script)
                (tmp / name).chmod(0o755)
            run = self.bridge(tmp, WAYLAND_DISPLAY='wayland-test')
            def clip(*args, **kw):
                result = run('xclip', '-selection', 'clipboard', *args, **kw)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            text = 'текст\n\n'.encode()
            clip(data=text)
            self.assertEqual(clip('-o'), text)
            self.assertEqual(clip('-o', '-t', 'TARGETS'), b'image/png\n')
            self.assertEqual(clip('-t', 'image/png', '-o'), b'PNG\0')
            self.assertEqual(run('xclip', '-in', '-selection', 'clipboard', data=b'hi').returncode, 0)
            self.assertEqual(run('xclip', '-out', '-selection', 'clipboard').stdout, b'hi')

    def test_wsl_xclip_uses_windows_clipboard(self):
        # Antigravity CLI pastes images with xclip TARGETS and image/png; under WSL the WSLg X11 clipboard
        # carries no images and can hang, so these calls go to the fixed Windows PowerShell scripts.
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / 'powershell.exe').write_text(
                '#!/bin/sh\nfor a; do last=$a; done\n'
                f'readlink /proc/self/fd/0 > {tmp}/stdin\n'
                'case $last in\n'
                f'  *Set-Clipboard*) cat > {tmp}/text;;\n'
                f'  *Get-Clipboard*) cat {tmp}/text; printf "\\r\\n";;\n'
                '  *ContainsImage*) printf "TARGETS\\r\\nimage/png\\r\\n";;\n'
                f'  *GetImage*) [ -e {tmp}/no-image ] && exit 1; printf "UE5HAA==\\r\\n";;\n'
                'esac\n')
            (tmp / 'powershell.exe').chmod(0o755)
            run = self.bridge(tmp, release='6.6.87.2-microsoft-standard-WSL2')
            self.assertTrue((tmp / 'windows-clipboard').exists())
            def clip(*args, **kw):
                result = run('xclip', '-selection', 'clipboard', *args, **kw)
                self.assertEqual(result.returncode, 0, result.stderr)
                return result.stdout
            clip('-i', data='строка 1\r\nстрока 2'.encode())
            self.assertEqual((tmp / 'text').read_bytes(), 'строка 1\r\nстрока 2'.encode())
            self.assertEqual(clip('-o'), 'строка 1\nстрока 2'.encode())
            # Windows PowerShell waits for the end of a redirected standard input, so reads get /dev/null.
            self.assertEqual((tmp / 'stdin').read_text().strip(), '/dev/null')
            self.assertEqual(clip('-t', 'TARGETS', '-o'), b'TARGETS\nimage/png\n')
            self.assertEqual(clip('-t', 'image/png', '-o'), b'PNG\0')
            self.assertEqual(run('xclip', '-in', '-selection', 'clipboard', data=b'agy text').returncode, 0)
            self.assertEqual(run('xclip', '-out', '-selection', 'clipboard').stdout, b'agy text')
            open_stdin = subprocess.Popen(
                ['python3', '-c',
                 'import runpy,sys; sys.exit(runpy.run_path(sys.argv[1])["client"]('
                 'sys.argv[2], sys.argv[3], sys.argv[4:]))',
                 str(ROOT / 'host-bridge.py'), str(tmp / 'control.sock'),
                 'xclip', '-selection', 'clipboard', '-t', 'TARGETS', '-o'],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            try:
                self.assertEqual(open_stdin.wait(timeout=5), 0)
                self.assertEqual(open_stdin.stdout.read(), b'TARGETS\nimage/png\n')
            finally:
                open_stdin.stdin.close()
                open_stdin.stdout.close()
                open_stdin.stderr.close()
            (tmp / 'no-image').touch()
            result = run('xclip', '-selection', 'clipboard', '-t', 'image/png', '-o')
            self.assertEqual((result.returncode, result.stdout), (1, b''))

    def test_host_transport(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            fake = tmp / 'ping'
            fake.write_text('#!/bin/sh\ncat\nprintf error >&2\nexit 37\n')
            fake.chmod(0o755)
            path = str(tmp / 'control.sock')
            server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path],
                                      env={**os.environ, 'PATH': raw + ':' + os.environ['PATH']})
            try:
                for _ in range(100):
                    if Path(path).exists():
                        break
                    time.sleep(.01)
                with socket.socket(socket.AF_UNIX) as conn:
                    conn.settimeout(5)
                    conn.connect(path)
                    request = json.dumps(dict(tool='ping', args=['127.0.0.1'], cwd='/home/agent/container-only-directory')).encode()
                    conn.sendall(struct.pack('!I', len(request)) + request + b'hello')
                    conn.shutdown(socket.SHUT_WR)
                    stream = conn.makefile('rb')
                    output = {b'O': b'', b'E': b'', b'X': b''}
                    while not output[b'X']:
                        kind = stream.read(1)
                        self.assertTrue(kind)
                        size = struct.unpack('!I', stream.read(4))[0]
                        output[kind] += stream.read(size)
                    self.assertEqual(output, {b'O': b'hello', b'E': b'error', b'X': b'37'})
            finally:
                server.terminate()
                server.wait(timeout=5)

    def test_ssh_banner_gate(self):
        for banner, expected in [(b'SSH-2.0-fixture\r\n', b'0'), (b'HTTP/1.1 200 OK\r\n', b'1')]:
            with self.subTest(banner=banner), tempfile.TemporaryDirectory() as raw:
                path = str(Path(raw) / 'control.sock')
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                port = listener.getsockname()[1]
                def endpoint():
                    remote, _ = listener.accept()
                    with remote:
                        remote.sendall(banner)
                        if expected == b'0':
                            remote.recv(1024)
                            remote.sendall(b'ssh payload')
                    listener.close()
                thread = threading.Thread(target=endpoint, daemon=True)
                thread.start()
                server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path])
                try:
                    for _ in range(100):
                        if Path(path).exists():
                            break
                        time.sleep(.01)
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(path)
                        request = json.dumps(dict(tool='connect', args=['127.0.0.1', str(port)], cwd=raw)).encode()
                        conn.sendall(struct.pack('!I', len(request)) + request + b'SSH-2.0-client\r\n')
                        conn.shutdown(socket.SHUT_WR)
                        stream = conn.makefile('rb')
                        received = b''
                        while True:
                            kind = stream.read(1)
                            self.assertTrue(kind)
                            size = struct.unpack('!I', stream.read(4))[0]
                            data = stream.read(size)
                            if kind == b'X':
                                self.assertEqual(data, expected)
                                break
                            received += data
                        if expected == b'0':
                            self.assertIn(b'ssh payload', received)
                finally:
                    server.terminate()
                    server.wait(timeout=5)
                    listener.close()
                    thread.join(timeout=5)

    def test_ssh_failure_names_its_cause(self):
        from unittest import mock
        with tempfile.TemporaryDirectory() as raw:
            run = self.bridge(Path(raw))

            def endpoint(reply):
                listener = socket.create_server(('127.0.0.1', 0))
                self.addCleanup(listener.close)

                def serve():
                    remote, _ = listener.accept()
                    with remote:
                        if reply.startswith(b'HTTP/1.1 403'):
                            remote.recv(1024)
                        remote.sendall(reply)
                threading.Thread(target=serve, daemon=True).start()
                return f'127.0.0.1:{listener.getsockname()[1]}'

            with socket.socket() as unused:
                unused.bind(('127.0.0.1', 0))  # bound but not listening: connections are refused
                closed = f'127.0.0.1:{unused.getsockname()[1]}'
                web, silent, proxy = endpoint(b'hello\n' * 50), endpoint(b''), endpoint(b'HTTP/1.1 403 Forbidden\r\n\r\n')
                for args, message in [
                    (closed.split(':'), f'cannot connect to {closed}: Connection refused'),
                    (web.split(':'), f'{web} is not an SSH endpoint'),
                    (silent.split(':'), f'no SSH banner from {silent}: connection closed'),
                    (['--http-proxy', closed, 'node.example', '22'],
                     f'cannot connect to node.example:22 through HTTP proxy {closed}: Connection refused'),
                    (['--http-proxy', proxy, 'node.example', '22'],
                     f'HTTP proxy {proxy} refused to connect to node.example:22'),
                ]:
                    with self.subTest(message=message):
                        result = run('connect', *args)
                        self.assertEqual(result.returncode, 1)
                        self.assertEqual(result.stderr.decode(), f'ai-box: {message}\n')

        bridge = self.load_bridge()
        silent = mock.MagicMock()
        silent.__enter__.return_value = silent
        silent.recv.side_effect = TimeoutError('timed out')
        for connection, message in [
            (dict(side_effect=TimeoutError('timed out')), 'cannot connect to server:22: timed out'),
            (dict(return_value=silent), 'no SSH banner from server:22: timed out'),
        ]:
            with self.subTest(message=message), mock.patch.object(bridge.socket, 'create_connection', **connection), \
                    self.assertRaises(bridge.Refused) as caught:
                bridge.connect_ssh(None, ['server', '22'])
            self.assertEqual(str(caught.exception), message)

    def test_ssh_through_http_proxy(self):
        for reply, expected in [(b'HTTP/1.1 200 Connection established\r\n\r\n', b'0'),
                                (b'HTTP/1.1 403 Forbidden\r\n\r\n', b'1')]:
            with self.subTest(reply=reply), tempfile.TemporaryDirectory() as raw:
                path = str(Path(raw) / 'control.sock')
                listener = socket.socket()
                listener.bind(('127.0.0.1', 0))
                listener.listen(1)
                port = listener.getsockname()[1]
                seen = {}

                def proxy():
                    remote, _ = listener.accept()
                    with remote:
                        request = b''
                        while not request.endswith(b'\r\n\r\n'):
                            request += remote.recv(1)
                        seen['request'] = request
                        remote.sendall(reply)
                        if expected == b'0':
                            remote.sendall(b'SSH-2.0-fixture\r\n')
                            remote.recv(1024)
                            remote.sendall(b'ssh payload')
                    listener.close()
                thread = threading.Thread(target=proxy, daemon=True)
                thread.start()
                server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path])
                try:
                    for _ in range(100):
                        if Path(path).exists():
                            break
                        time.sleep(.01)
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(path)
                        args = ['--http-proxy', f'127.0.0.1:{port}', 'node.example', '40000']
                        request = json.dumps(dict(tool='connect', args=args, cwd=raw)).encode()
                        conn.sendall(struct.pack('!I', len(request)) + request + b'SSH-2.0-client\r\n')
                        conn.shutdown(socket.SHUT_WR)
                        stream = conn.makefile('rb')
                        received = b''
                        while True:
                            kind = stream.read(1)
                            self.assertTrue(kind)
                            data = stream.read(struct.unpack('!I', stream.read(4))[0])
                            if kind == b'X':
                                self.assertEqual(data, expected)
                                break
                            received += data
                    self.assertTrue(seen['request'].startswith(b'CONNECT node.example:40000 HTTP/1.1\r\n'))
                    if expected == b'0':
                        self.assertIn(b'ssh payload', received)
                finally:
                    server.terminate()
                    server.wait(timeout=5)
                    listener.close()
                    thread.join(timeout=5)

    # The scripts Claude Code passes to powershell.exe when it thinks it runs in WSL.
    SET_SCRIPT = '[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())'
    GET_SCRIPT = '[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw'
    IMAGE_SCRIPT = ('Add-Type -AssemblyName System.Windows.Forms; $i = [System.Windows.Forms.Clipboard]::GetImage(); '
                    'if ($null -eq $i) { exit 1 }; try { $ms = New-Object System.IO.MemoryStream; '
                    '$i.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); [Convert]::ToBase64String($ms.ToArray()) } '
                    'catch { [char]33 }')

    def test_powershell_clipboard_shim(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            xclip_store, bridge_store = tmp / 'xclip-clipboard', tmp / 'host-clipboard'
            (tmp / 'xclip').write_text(f'#!/bin/sh\nfor a; do last=$a; done\n'
                                       f'if [ "$last" = -i ]; then cat > {xclip_store}; else cat {xclip_store}; fi\n')
            bridge = tmp / 'bridge'
            bridge.write_text(f'#!/bin/sh\n[ -z "$BRIDGE_DOWN" ] || {{ echo down >&2; exit 1; }}\n'
                              f'case $1 in set) cat > {bridge_store};; get) cat {bridge_store};; image) echo UE5H;; esac\n')
            for fake in (tmp / 'xclip', bridge):
                fake.chmod(0o755)
            env = {**os.environ, 'PATH': raw + ':' + os.environ['PATH'], 'AI_BOX_CLIPBOARD_BRIDGE': str(bridge)}
            shim = [str(ROOT / 'powershell-clipboard.sh'), '-NoProfile', '-NonInteractive', '-Command']

            # The host bridge (Windows PowerShell, so Win+V history sees it) is preferred.
            subprocess.run([*shim, self.SET_SCRIPT], input='copied\ntext\n', text=True, env=env, check=True)
            self.assertEqual(bridge_store.read_text(), 'copied\ntext\n')
            self.assertFalse(xclip_store.exists())
            result = subprocess.run([*shim, self.GET_SCRIPT], capture_output=True, text=True, env=env, check=True)
            self.assertEqual(result.stdout, 'copied\ntext\n')
            # Claude Code pastes images by decoding base64 PNG from this script; WSLg syncs only text to X11.
            result = subprocess.run([*shim, '-Sta', '-Command', self.IMAGE_SCRIPT], capture_output=True, text=True, env=env, check=True)
            self.assertEqual(result.stdout, 'UE5H\n')

            # Without the bridge, the X11/WSLg clipboard is used.
            env['BRIDGE_DOWN'] = '1'
            subprocess.run([*shim, self.SET_SCRIPT], input='fallback', text=True, env=env, check=True)
            self.assertEqual(xclip_store.read_text(), 'fallback')
            result = subprocess.run([*shim, self.GET_SCRIPT], capture_output=True, text=True, env=env, check=True)
            self.assertEqual(result.stdout, 'fallback')
            result = subprocess.run([*shim, self.IMAGE_SCRIPT], capture_output=True, text=True, env=env, check=True)
            self.assertEqual(result.stdout, 'ZmFsbGJhY2s=\n')
            xclip_store.write_text('')
            result = subprocess.run([*shim, self.IMAGE_SCRIPT], capture_output=True, text=True, env=env)
            self.assertEqual((result.returncode, result.stdout), (1, ''))

            result = subprocess.run([*shim, 'Remove-Item C:\\'], capture_output=True, text=True, env=env)
            self.assertEqual(result.returncode, 127)
            self.assertIn('not available in ai-box', result.stderr)

    def test_host_clipboard_runs_only_fixed_scripts(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            fake = tmp / 'powershell.exe'
            fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {tmp}/args\ncat\n')
            fake.chmod(0o755)
            path = str(tmp / 'control.sock')
            server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path],
                                      env={**os.environ, 'PATH': raw + ':' + os.environ['PATH']})
            try:
                for _ in range(100):
                    if Path(path).exists():
                        break
                    time.sleep(.01)

                def call(args):
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(path)
                        request = json.dumps(dict(tool='clipboard', args=args, cwd=raw)).encode()
                        conn.sendall(struct.pack('!I', len(request)) + request + 'текст'.encode())
                        conn.shutdown(socket.SHUT_WR)
                        stream = conn.makefile('rb')
                        output = {b'O': b'', b'E': b'', b'X': b''}
                        while not output[b'X']:
                            kind = stream.read(1)
                            output[kind] += stream.read(struct.unpack('!I', stream.read(4))[0])
                        return output

                self.assertEqual(call(['set']), {b'O': 'текст'.encode(), b'E': b'', b'X': b'0'})
                self.assertEqual((tmp / 'args').read_text().splitlines(),
                                 ['-NoProfile', '-NonInteractive', '-Sta', '-Command', self.SET_SCRIPT])
                call(['get'])
                self.assertEqual((tmp / 'args').read_text().splitlines()[-1], self.GET_SCRIPT)
                call(['image'])
                self.assertIn('[System.Windows.Forms.Clipboard]::GetImage()', (tmp / 'args').read_text().splitlines()[-1])
                call(['types'])
                self.assertIn('ContainsImage()', (tmp / 'args').read_text().splitlines()[-1])
                for args in (['set', 'extra'], ['Remove-Item C:\\'], []):
                    with self.subTest(args=args):
                        self.assertEqual(call(args)[b'X'], b'1')
            finally:
                server.terminate()
                server.wait(timeout=5)

    def test_host_mcp_reaches_only_listed_endpoints(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)

            def echo(listener):
                def serve():
                    while True:
                        try:
                            remote, _ = listener.accept()
                        except OSError:
                            return
                        with remote:
                            while data := remote.recv(65536):
                                remote.sendall(b'echo:' + data)
                threading.Thread(target=serve, daemon=True).start()
                return listener

            unix = socket.socket(socket.AF_UNIX)
            unix.bind(str(tmp / 'stdio.sock'))
            unix.listen(4)
            tcp = socket.socket()
            tcp.bind(('127.0.0.1', 0))
            tcp.listen(4)
            unlisted = socket.socket()
            unlisted.bind(('127.0.0.1', 0))
            unlisted.listen(4)
            for listener in (unix, tcp, unlisted):
                echo(listener)
            (tmp / 'ai-box').mkdir()
            (tmp / 'ai-box' / 'host-mcp.json').write_text(json.dumps({
                'stdio': {'unix': str(tmp / 'stdio.sock')}, 'web': {'port': tcp.getsockname()[1]}}))
            path = str(tmp / 'control.sock')
            server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path],
                                      env={**os.environ, 'XDG_CONFIG_HOME': raw})
            try:
                for _ in range(100):
                    if Path(path).exists():
                        break
                    time.sleep(.01)

                def call(args):
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(path)
                        request = json.dumps(dict(tool='mcp', args=args, cwd=raw)).encode()
                        conn.sendall(struct.pack('!I', len(request)) + request + b'{"jsonrpc":"2.0"}\n')
                        conn.shutdown(socket.SHUT_WR)
                        stream = conn.makefile('rb')
                        output = {b'O': b'', b'E': b'', b'X': b''}
                        while not output[b'X']:
                            kind = stream.read(1)
                            output[kind] += stream.read(struct.unpack('!I', stream.read(4))[0])
                        return output

                for name in ('stdio', 'web'):
                    with self.subTest(name=name):
                        self.assertEqual(call([name]), {b'O': b'echo:{"jsonrpc":"2.0"}\n', b'E': b'', b'X': b'0'})
                for args in (['missing'], [str(unlisted.getsockname()[1])], ['stdio', 'web'], []):
                    with self.subTest(args=args):
                        self.assertEqual(call(args)[b'X'], b'1')
            finally:
                server.terminate()
                server.wait(timeout=5)
                for listener in (unix, tcp, unlisted):
                    listener.close()

    def test_pgrep_and_pkill_ignore_the_calling_shell(self):
        with tempfile.TemporaryDirectory() as raw:
            for tool in ('pgrep', 'pkill'):
                (Path(raw) / tool).symlink_to(ROOT / 'procps-shim.sh')
            env = {**os.environ, 'PATH': f'{raw}:' + os.environ['PATH']}
            name = f'aibox-{uuid.uuid4().hex}'

            def shell(script):
                return subprocess.run(['bash', '-c', script], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(shell(f'while pgrep -f {name}; do sleep .1; done; echo done').stdout, 'done\n')
            self.assertEqual(shell(f'pkill -f {name}; echo "code $?"').stdout, 'code 1\n')
            # Other processes still match, with every spelling of the signal.
            for signal_args in ('', '-9', '-KILL', '--signal TERM'):
                with self.subTest(signal_args=signal_args):
                    target = subprocess.Popen(['bash', '-c', 'read -r _', name], stdin=subprocess.PIPE)
                    self.addCleanup(target.stdin.close)
                    self.assertEqual(shell(f'pgrep -f {name}; echo').stdout.split(), [str(target.pid)])
                    self.assertEqual(shell(f'pkill {signal_args} -f {name}; echo "code $?"').stdout, 'code 0\n')
                    self.assertLess(target.wait(timeout=5), 0)

    def test_docker_port_reaches_only_ports_containers_publish(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            services = [socket.create_server(('127.0.0.1', 0)) for _ in range(4)]
            published, unpublished, blocked, other_address = (s.getsockname()[1] for s in services)

            def answer(listener):
                while True:
                    try:
                        remote, _ = listener.accept()
                    except OSError:
                        return
                    with remote:
                        while data := remote.recv(65536):
                            remote.sendall(b'echo:' + data)
            for service in services:
                threading.Thread(target=answer, args=(service,), daemon=True).start()
                self.addCleanup(service.close)

            def entry(port, ip='0.0.0.0', kind='tcp'):
                return {'IP': ip, 'PrivatePort': 5432, 'PublicPort': port, 'Type': kind}
            containers = [{'Ports': [entry(published), entry(published, '::'), {'PrivatePort': 80, 'Type': 'tcp'}]},
                          {'Ports': [entry(blocked, '127.0.0.1'), entry(17080), entry(5353), entry(other_address, '192.0.2.1'),
                                     entry(unpublished, kind='udp')]}, {'Ports': None}]
            docker = socket.socket(socket.AF_UNIX)
            docker.bind(str(tmp / 'docker.sock'))
            docker.listen(16)
            self.addCleanup(docker.close)

            def docker_api():
                while True:
                    try:
                        client, _ = docker.accept()
                    except OSError:
                        return
                    with client:
                        client.recv(65536)
                        body = json.dumps(containers).encode()
                        client.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            threading.Thread(target=docker_api, daemon=True).start()
            run = self.bridge(tmp, AI_BOX_DOCKER_SOCKET=str(tmp / 'docker.sock'), BLOCKED_DOCKER_PORTS=f' {blocked}, 1')

            result = run('docker-port', str(published), data=b'hi')
            self.assertEqual((result.returncode, result.stdout), (0, b'echo:hi'))
            for port in (unpublished, blocked, other_address, 17080, 5353):
                with self.subTest(port=port):
                    result = run('docker-port', str(port), data=b'hi')
                    self.assertEqual((result.returncode, result.stdout), (1, b''))
                    self.assertIn(b'not published', result.stderr)
            # The list is streamed: one line now, another one after a container stops.
            with socket.socket(socket.AF_UNIX) as conn:
                conn.settimeout(5)
                conn.connect(str(tmp / 'control.sock'))
                request = json.dumps(dict(tool='docker-ports', args=[], cwd=raw)).encode()
                conn.sendall(struct.pack('!I', len(request)) + request)
                stream = conn.makefile('rb')

                def line():
                    self.assertEqual(stream.read(1), b'O')
                    return stream.read(struct.unpack('!I', stream.read(4))[0])
                self.assertEqual(line(), f'{published}\n'.encode())
                containers.clear()
                self.assertEqual(line(), b'\n')

    def test_host_mcp_config_validation(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('host_bridge', ROOT / 'host-bridge.py')
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        with tempfile.TemporaryDirectory() as raw:
            path = Path(raw) / 'host-mcp.json'
            self.assertEqual(bridge.host_mcp_servers(path), {})
            path.write_text('{"telegram": {"port": 8765}, "remnawave": {"unix": "/run/user/1000/r.sock"}}')
            self.assertEqual(bridge.host_mcp_servers(path),
                             {'telegram': ('port', 8765), 'remnawave': ('unix', '/run/user/1000/r.sock')})
            for bad in ('[]', '{"Bad Name": {"port": 1}}', '{"x": {"port": 53}}', '{"x": {"port": true}}',
                        '{"x": {"unix": "relative.sock"}}', '{"x": {"port": 1, "unix": "/a"}}',
                        '{"x; rm": {"port": 1}}'):
                with self.subTest(bad=bad):
                    path.write_text(bad)
                    with self.assertRaises(ValueError):
                        bridge.host_mcp_servers(path)

    def test_orca_path_translation(self):
        import importlib.util
        from pathlib import PurePosixPath as P
        spec = importlib.util.spec_from_file_location('host_bridge', ROOT / 'host-bridge.py')
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            (tmp / 'dev/proj').mkdir(parents=True)
            (tmp / 'bridge').mkdir()
            shot = tmp / 'Temp/shot one.png'
            shot.parent.mkdir()
            shot.write_bytes(b'png')
            old = tmp / 'Temp/old.txt'
            old.write_text('mentioned, not produced')
            os.utime(old, (0, 0))
            paths = bridge.OrcaPaths([(P(tmp / 'dev'), P('/home/user/dev'))], tmp / 'bridge',
                                     windows=True, distro='arch')
            unc = chr(92) * 2 + 'wsl.localhost' + chr(92) + 'arch' + str(tmp).replace('/', chr(92))
            self.assertEqual(paths.arguments(['upload', '--files', '/home/user/dev/proj/a,/home/user/dev/proj/b',
                                              '--selector', '/html/body', '--worktree', 'path:/home/user/dev/proj']),
                             ['upload', '--files', unc + r'\dev\proj\a,' + unc + r'\dev\proj\b',
                              '--selector', '/html/body', '--worktree', 'path:' + unc + r'\dev\proj'])
            self.assertEqual(paths.arguments(['cookie', 'set', '--path', '/api']), ['cookie', 'set', '--path', '/api'])
            for refused in (['download', '--path', '/tmp/x.png'], ['--body-file=/tmp/x'], ['--worktree', 'path:/tmp']):
                with self.subTest(refused=refused), self.assertRaises(bridge.Refused):
                    paths.arguments(refused)
            self.assertEqual(bridge.OrcaPaths([(P(tmp / 'dev'), P('/home/user/dev'))], None, windows=False)
                             .arguments(['--path', '/home/user/dev/proj']), ['--path', str(tmp / 'dev/proj')])
            self.assertTrue(bridge.targets_paired_server(['tab', 'list', '--environment', 'archlinux (WSL)']))
            self.assertFalse(bridge.targets_paired_server(['tab', 'list', '--environment=local']))

            text, notes = paths.output(f'Saved to {unc}{chr(92)}Temp{chr(92)}shot one.png (png)\n'.encode())
            self.assertRegex(text.decode(), r'^Saved to /run/ai-box-host/files/\w{8}-shot one\.png \(png\)\n$')
            self.assertEqual((tmp / 'bridge/files' / text.decode().split('/')[-1][:-7]).read_bytes(), b'png')
            text, _ = paths.output((json.dumps({'path': str(shot), 'selector': '/html/body'}) + '\n').encode())
            self.assertTrue(json.loads(text)['path'].startswith('/run/ai-box-host/files/'))
            line = f'see {tmp}/dev/proj, {old} and https://x.io/a or and/or\n'
            self.assertEqual(paths.output(line.encode())[0].decode(),
                             f'see /home/user/dev/proj, {old} and https://x.io/a or and/or\n')
            bridge.MAX_COPY = 1
            line = json.dumps({'path': str(shot)}).encode()
            text, notes = paths.output(line)
            self.assertEqual(text, line)
            self.assertIn(b'larger than', notes)

    def test_orca_binary_on_linux(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('host_bridge', ROOT / 'host-bridge.py')
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        with tempfile.TemporaryDirectory() as raw:
            home, path = Path(raw) / 'home', Path(raw) / 'path'
            path.mkdir()
            (path / 'orca').write_text('#!/bin/sh\n')  # the GNOME screen reader, not Orca
            (path / 'orca').chmod(0o755)
            env = {'PATH': str(path)}
            find = lambda environ: bridge.orca_binary(environ, home=home, wsl=False)
            self.assertIsNone(find(env))
            launcher = home / '.local/bin/orca-ide'
            launcher.parent.mkdir(parents=True)
            launcher.write_text('#!/bin/sh\n')
            launcher.chmod(0o755)
            self.assertEqual(find(env), str(launcher))
            (path / 'orca-ide').write_text('#!/bin/sh\n')
            (path / 'orca-ide').chmod(0o755)
            self.assertEqual(find(env), str(path / 'orca-ide'))
            self.assertEqual(find({**env, 'AI_BOX_ORCA': '/x/orca'}), '/x/orca')

    def test_orca_output_through_bridge(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            project = tmp / 'project'
            project.mkdir()
            fake = tmp / 'orca'
            fake.write_text(f'#!/bin/sh\necho "$@"\nprintf x > {tmp}/made.png\necho "{{\\"path\\": \\"{tmp}/made.png\\"}}"\n')
            fake.chmod(0o755)
            path = str(tmp / 'control.sock')
            env = {**os.environ, 'AI_BOX_ORCA': str(fake),
                   'AI_BOX_MOUNTS': json.dumps([[str(project), '/home/user/dev/project', 'rw']])}
            server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', path], env=env)
            try:
                for _ in range(100):
                    if Path(path).exists():
                        break
                    time.sleep(.01)

                def run(args):
                    with socket.socket(socket.AF_UNIX) as conn:
                        conn.settimeout(5)
                        conn.connect(path)
                        request = json.dumps(dict(tool='orca', args=args, cwd='/')).encode()
                        conn.sendall(struct.pack('!I', len(request)) + request)
                        conn.shutdown(socket.SHUT_WR)
                        stream = conn.makefile('rb')
                        output = {b'O': b'', b'E': b'', b'X': b''}
                        while not output[b'X']:
                            kind = stream.read(1)
                            output[kind] += stream.read(struct.unpack('!I', stream.read(4))[0])
                        return output

                output = run(['upload', '--files', '/home/user/dev/project/a.txt'])
                lines = output[b'O'].decode().splitlines()
                self.assertEqual(lines[0], f'upload --files {project}/a.txt')
                copied = json.loads(lines[1])['path']
                # The host path, which Orca can open for its chat preview.
                self.assertEqual(Path(copied).parent, tmp / 'files')
                self.assertEqual(Path(copied).read_text(), 'x')
                output = run(['download', '--path', '/tmp/outside.png'])
                self.assertEqual(output[b'X'], b'1')
                self.assertIn(b'not in a mounted directory', output[b'E'])
            finally:
                server.terminate()
                server.wait(timeout=5)

    def load_bridge(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('host_bridge', ROOT / 'host-bridge.py')
        bridge = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bridge)
        return bridge

    def test_orca_paste_sync_rules_and_hardlink_fallback(self):
        import errno
        from unittest import mock
        bridge = self.load_bridge()
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            source = tmp / 'src'
            mirror = tmp / 'mirror'
            outside = tmp / 'secret.txt'
            source.mkdir()
            outside.write_text('outside')

            # Valid single file and single-level directory (including a .tmp.* filename).
            (source / 'orca-paste-123.png').write_bytes(b'png-data')
            sub = source / 'orca-paste-dir'
            sub.mkdir()
            (sub / 'report.txt').write_text('hello')
            (sub / '.tmp.note').write_text('keep')
            (sub / 'evil-link').symlink_to(outside)

            # Empty / symlink-only directory must not be mirrored.
            empty_dir = source / 'orca-paste-empty'
            empty_dir.mkdir()
            (empty_dir / 'only-link').symlink_to(outside)

            # Ignored entries: unrelated name, symlink, oversized file.
            (source / 'unrelated.png').write_bytes(b'nope')
            (source / 'orca-paste-link.png').symlink_to(outside)
            (source / 'orca-paste-big.bin').write_bytes(b'0123456789ABCDEF')

            # Leftover staging file in mirror must be pruned.
            mirror.mkdir(parents=True, exist_ok=True)
            (mirror / '.tmp.stale').write_text('stale')

            # Non-matching UID mirrors nothing.
            bridge.sync_orca_paste(source, mirror, max_size=10, uid=os.getuid() + 1)
            self.assertEqual(list(mirror.iterdir()) if mirror.exists() else [], [])

            # Matching UID mirrors only valid entries within max_size.
            bridge.sync_orca_paste(source, mirror, max_size=10, uid=os.getuid())
            self.assertEqual((mirror / 'orca-paste-123.png').read_bytes(), b'png-data')
            self.assertEqual((mirror / 'orca-paste-dir' / 'report.txt').read_text(), 'hello')
            self.assertEqual((mirror / 'orca-paste-dir' / '.tmp.note').read_text(), 'keep')
            self.assertFalse((mirror / 'orca-paste-dir' / 'evil-link').exists())
            self.assertFalse((mirror / 'orca-paste-empty').exists())
            self.assertFalse((mirror / '.tmp.stale').exists())
            self.assertFalse((mirror / 'unrelated.png').exists())
            self.assertFalse((mirror / 'orca-paste-link.png').exists())
            self.assertFalse((mirror / 'orca-paste-big.bin').exists())

            # Deleting host file/dir removes mirrored copies.
            (source / 'orca-paste-123.png').unlink()
            (sub / 'report.txt').unlink()
            (sub / '.tmp.note').unlink()
            (sub / 'evil-link').unlink()
            sub.rmdir()
            bridge.sync_orca_paste(source, mirror, max_size=10, uid=os.getuid())
            self.assertFalse((mirror / 'orca-paste-123.png').exists())
            self.assertFalse((mirror / 'orca-paste-dir').exists())

            # Cross-device and unsupported hardlink errors fall back to safe O_NOFOLLOW copy.
            for err_code in (errno.EXDEV, errno.EOPNOTSUPP):
                name = f'orca-paste-copy-{err_code}.png'
                (source / name).write_bytes(b'copied')
                with mock.patch.object(bridge.os, 'link', side_effect=OSError(err_code, 'no link')):
                    bridge.sync_orca_paste(source, mirror, max_size=10, uid=os.getuid())
                copied = mirror / name
                self.assertEqual(copied.read_bytes(), b'copied')
                self.assertNotEqual(copied.stat().st_ino, (source / name).stat().st_ino)
            self.assertFalse(any(p.name.startswith('.tmp.') for p in mirror.iterdir()))

    def test_orca_paste_mirrored_live_by_bridge(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            host_tmp = tmp / 'host-tmp'
            host_tmp.mkdir()
            bridge_dir = tmp / 'bridge'
            bridge_dir.mkdir()
            (host_tmp / 'orca-paste-pre.png').write_bytes(b'pre')
            pre_dir = host_tmp / 'orca-paste-pre-dir'
            pre_dir.mkdir()
            (pre_dir / 'note.txt').write_text('pre-note')
            (host_tmp / 'other.tmp').write_text('ignore')

            sock_path = bridge_dir / 'control.sock'
            env = {**os.environ, 'TMPDIR': str(host_tmp)}
            server = subprocess.Popen(['python3', str(ROOT / 'host-bridge.py'), '--serve', str(sock_path)], env=env)
            try:
                for _ in range(100):
                    if sock_path.exists():
                        break
                    time.sleep(0.01)
                self.assertTrue(sock_path.exists())
                mirror = bridge_dir / 'orca-paste'
                # Pre-existing entries must already be mirrored when control.sock appears.
                self.assertEqual((mirror / 'orca-paste-pre.png').read_bytes(), b'pre')
                self.assertEqual((mirror / 'orca-paste-pre-dir' / 'note.txt').read_text(), 'pre-note')
                self.assertFalse((mirror / 'other.tmp').exists())

                # New entries appear while bridge runs.
                live_file = host_tmp / 'orca-paste-live.png'
                live_file.write_bytes(b'live')
                live_dir = host_tmp / 'orca-paste-live-dir'
                live_dir.mkdir()
                (live_dir / 'img.png').write_bytes(b'img')
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if (mirror / 'orca-paste-live.png').exists() and (mirror / 'orca-paste-live-dir' / 'img.png').exists():
                        break
                    time.sleep(0.05)
                self.assertEqual((mirror / 'orca-paste-live.png').read_bytes(), b'live')
                self.assertEqual((mirror / 'orca-paste-live-dir' / 'img.png').read_bytes(), b'img')

                # Deleted host entries are removed from mirror.
                live_file.unlink()
                (live_dir / 'img.png').unlink()
                live_dir.rmdir()
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if not (mirror / 'orca-paste-live.png').exists() and not (mirror / 'orca-paste-live-dir').exists():
                        break
                    time.sleep(0.05)
                self.assertFalse((mirror / 'orca-paste-live.png').exists())
                self.assertFalse((mirror / 'orca-paste-live-dir').exists())
            finally:
                server.terminate()
                server.wait(timeout=5)

    def test_sync_paste_links_once_and_watch(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            mirror = tmp / 'mirror'
            target = tmp / 'target'
            mirror.mkdir()
            target.mkdir()

            # Mirrored entries: valid file, valid dir, ignored .tmp.* and non-orca-paste-*.
            (mirror / 'orca-paste-a.png').write_bytes(b'a')
            (mirror / 'orca-paste-dir').mkdir()
            (mirror / 'orca-paste-dir' / 'doc.txt').write_text('doc')
            (mirror / '.tmp.orca-paste-partial').write_bytes(b'part')
            (mirror / 'unrelated.txt').write_text('nope')

            # Pre-existing real file and unrelated symlink in target must stay untouched.
            real = target / 'orca-paste-real.png'
            real.write_bytes(b'real')
            (mirror / 'orca-paste-real.png').write_bytes(b'mirror-real')
            other = target / 'orca-paste-other.png'
            other.symlink_to('/somewhere/else')

            res = subprocess.run(
                ['python3', str(ROOT / 'host-bridge.py'), '--sync-paste-once', str(mirror), str(target)],
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(os.readlink(target / 'orca-paste-a.png'), str(mirror / 'orca-paste-a.png'))
            self.assertEqual(os.readlink(target / 'orca-paste-dir'), str(mirror / 'orca-paste-dir'))
            self.assertFalse((target / '.tmp.orca-paste-partial').exists())
            self.assertFalse((target / 'unrelated.txt').exists())
            self.assertFalse(real.is_symlink())
            self.assertEqual(real.read_bytes(), b'real')
            self.assertEqual(os.readlink(other), '/somewhere/else')

            # Removing mirrored entry removes its managed symlink, leaving unrelated entries intact.
            (mirror / 'orca-paste-a.png').unlink()
            res = subprocess.run(
                ['python3', str(ROOT / 'host-bridge.py'), '--sync-paste-once', str(mirror), str(target)],
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertFalse(os.path.lexists(target / 'orca-paste-a.png'))
            self.assertTrue(os.path.lexists(target / 'orca-paste-dir'))
            self.assertEqual(os.readlink(other), '/somewhere/else')
            self.assertEqual(real.read_bytes(), b'real')

            # Continuous watcher updates symlinks live and exits 0 on SIGTERM.
            watcher = subprocess.Popen(
                ['python3', str(ROOT / 'host-bridge.py'), '--sync-paste', str(mirror), str(target)],
            )
            try:
                live = mirror / 'orca-paste-live.png'
                live.write_bytes(b'live')
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if os.path.lexists(target / 'orca-paste-live.png'):
                        break
                    time.sleep(0.05)
                self.assertEqual(os.readlink(target / 'orca-paste-live.png'), str(live))

                live.unlink()
                deadline = time.time() + 2.0
                while time.time() < deadline:
                    if not os.path.lexists(target / 'orca-paste-live.png'):
                        break
                    time.sleep(0.05)
                self.assertFalse(os.path.lexists(target / 'orca-paste-live.png'))
            finally:
                watcher.terminate()
                code = watcher.wait(timeout=5)
            self.assertEqual(code, 0)

    def test_session_copy_and_retry(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            source = tmp / 'source/project'
            source.mkdir(parents=True)
            project = tmp / 'project'
            project.mkdir()
            session = str(uuid.uuid4())
            transcript = source / (session + '.jsonl')
            unc = chr(92) * 2 + 'wsl.localhost' + chr(92) + 'archlinux' + str(project).replace('/', chr(92))
            rows = [dict(type='user', cwd=unc, version='2.1.202', message={'content': 'fixture'}),
                    dict(type='assistant', cwd=unc, version='2.1.202', message={'content': 'saved context'})]
            transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows))
            child = source / session / 'subagents'
            child.mkdir(parents=True)
            (child / 'agent-test.jsonl').write_text(json.dumps(rows[1]) + '\n')
            history = tmp / 'file-history' / session
            history.mkdir(parents=True)
            (history / 'file-backup').write_text('fixture backup')
            unrelated = source.parent / 'unrelated-project'
            unrelated.mkdir()
            (unrelated / (str(uuid.uuid4()) + '.jsonl')).write_text(json.dumps(dict(type='assistant', cwd='/other-project')) + '\n{partial')
            stage = tmp / 'stage'
            subprocess.run(['python3', str(ROOT / 'session-import.py'), '--prepare', str(stage),
                            str(project), str(source.parent)], check=True)
            env = {**os.environ, 'HOME': str(tmp / 'home')}
            command = ['python3', str(ROOT / 'session-import.py'), '--install', str(stage)]
            subprocess.run(command, cwd=project, env=env, check=True)
            installed = next((tmp / 'home/.claude/projects').glob('*/*.jsonl'))
            self.assertIn('saved context', installed.read_text())
            self.assertEqual(json.loads(installed.read_text().splitlines()[0])['cwd'], str(project))
            self.assertEqual((tmp / 'home/.claude/file-history' / session / 'file-backup').read_text(), 'fixture backup')
            self.assertTrue((installed.with_suffix('') / 'subagents/agent-test.jsonl').exists())
            installed.write_text(installed.read_text() + '{"type":"assistant","message":"continued"}\n')
            subprocess.run(command, cwd=project, env=env, check=True)
            self.assertIn('continued', installed.read_text())
            self.assertNotIn('continued', transcript.read_text())
            transcript.write_text('{"incomplete":')
            result = subprocess.run(['python3', str(ROOT / 'session-import.py'), '--prepare',
                                     str(tmp / 'broken'), str(project), str(source.parent)],
                                    capture_output=True)
            self.assertNotEqual(result.returncode, 0)

    def test_import_rejects_subagent_symlink(self):
        with tempfile.TemporaryDirectory() as raw:
            tmp = Path(raw)
            source = tmp / 'source/project'
            source.mkdir(parents=True)
            session = str(uuid.uuid4())
            (source / (session + '.jsonl')).write_text(json.dumps(dict(type='assistant', cwd='/project')) + '\n')
            outside = tmp / 'outside'
            outside.mkdir()
            (outside / 'fake-credential').write_text('must stay outside')
            for ancestor in (False, True):
                with self.subTest(session_dir_symlink=ancestor):
                    associated = source / session
                    if ancestor:
                        associated.symlink_to(outside, target_is_directory=True)
                    else:
                        associated.mkdir()
                        (associated / 'subagents').symlink_to(outside, target_is_directory=True)
                    stage = tmp / ('stage-' + str(ancestor))
                    result = subprocess.run(['python3', str(ROOT / 'session-import.py'), '--prepare',
                                             str(stage), '/project', str(source.parent)], capture_output=True)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertFalse(any(p.name == 'fake-credential' for p in stage.rglob('*')))
                    if ancestor:
                        associated.unlink()
                    else:
                        (associated / 'subagents').unlink()
                        associated.rmdir()


if __name__ == '__main__':
    unittest.main()
