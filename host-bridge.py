#!/usr/bin/env python3
"""Private Unix-socket transport for the explicitly allowed host tools."""
import json
import getopt
import ipaddress
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading

TOOLS = {'connect', 'ping', 'orca', 'clipboard', 'mcp'}
# Writing through Windows PowerShell, unlike the WSLg X11 clipboard sync, puts copies into Win+V history.
CLIPBOARD_SCRIPTS = {
    'set': '[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())',
    'get': '[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw',
}
WINDOWS_POWERSHELL = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
CHILDREN = set()
MCP_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
RESERVED_PORTS = {53, 17080}  # the profile's resolver and port-forwarding relay


def host_mcp_path(environ=os.environ):
    base = environ.get('XDG_CONFIG_HOME') or str(Path.home() / '.config')
    return Path(base) / 'ai-box' / 'host-mcp.json'


def host_mcp_servers(path=None):
    """Host MCP endpoints the host owner allows: {name: ('unix', path) or ('port', number)}."""
    path = path or host_mcp_path()
    try:
        raw = json.loads(Path(path).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(raw, dict):
        raise ValueError(f'{path}: expected an object of named servers')
    servers = {}
    for name, entry in raw.items():
        if not MCP_NAME.fullmatch(name) or not isinstance(entry, dict) or len(entry) != 1:
            raise ValueError(f'{path}: {name!r} needs a lowercase name and exactly one of "unix" or "port"')
        kind, value = next(iter(entry.items()))
        if kind == 'unix' and isinstance(value, str) and os.path.isabs(value):
            servers[name] = ('unix', value)
        elif (kind == 'port' and isinstance(value, int) and not isinstance(value, bool)
              and 1 <= value <= 65535 and value not in RESERVED_PORTS):
            servers[name] = ('port', value)
        else:
            raise ValueError(f'{path}: {name!r} needs an absolute "unix" path or a "port" other than 53 and 17080')
    return servers


def ping_args(args, resolve=False):
    options, targets = getopt.gnu_getopt(args, '46aAbBc:CdDe:fF:hHi:I:l:LaLm:M:nNOop:qQ:rRs:S:t:T:UvVw:W:')
    if any(option == '-6' for option, _ in options):
        raise ValueError('only IPv4 echo is allowed')
    if not targets and any(option in ('-h', '-V') for option, _ in options):
        return [option for option, _ in options]
    if len(targets) != 1:
        raise ValueError('one ping destination required')
    target = targets[0]
    if resolve:
        target = socket.getaddrinfo(target, None, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
    target = str(ipaddress.IPv4Address(target))
    result = ['-4']
    for option, value in options:
        result.append(option)
        if value:
            result.append(value)
    return [*result, '-n', target]


def receive(stream, count):
    data = bytearray()
    while len(data) < count:
        part = stream.recv(count - len(data))
        if not part:
            raise EOFError
        data.extend(part)
    return bytes(data)


def frame(stream, kind, data):
    stream.sendall(kind + struct.pack('!I', len(data)) + data)


def parse_port(value):
    port = int(value)
    if not 1 <= port <= 65535:
        raise ValueError('invalid port')
    return port


def open_route(host, port, proxy):
    """Connect from the host, directly or through an HTTP CONNECT proxy the host can reach."""
    if not proxy:
        return socket.create_connection((host, port), timeout=15)
    proxy_host, _, proxy_port = proxy.rpartition(':')
    if not proxy_host or any(c in host for c in '\r\n\t /@'):
        raise ValueError('invalid proxy or host')
    remote = socket.create_connection((proxy_host.strip('[]'), parse_port(proxy_port)), timeout=15)
    try:
        target = f'[{host}]:{port}' if ':' in host else f'{host}:{port}'
        remote.sendall(f'CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n'.encode())
        response = bytearray()
        while not response.endswith(b'\r\n\r\n'):
            part = remote.recv(1)
            if not part or len(response) > 8192:
                raise ValueError('proxy closed the connection')
            response.extend(part)
        status = response.split(b'\r\n', 1)[0].split()
        if len(status) < 2 or not status[0].startswith(b'HTTP/') or status[1] != b'200':
            raise ValueError('proxy refused CONNECT')
        return remote
    except BaseException:
        remote.close()
        raise


def close_quietly(remote):
    """Wake the reader blocked on `remote`; the session may already have closed it."""
    try:
        remote.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def connect_ssh(conn, args):
    proxy = None
    if len(args) == 4 and args[0] == '--http-proxy':
        proxy, args = args[1], args[2:]
    host, port = args
    port = parse_port(port)
    with open_route(host, port, proxy) as remote:
        # Only SSH endpoints qualify for the direct host exception.
        banner = bytearray()
        for _ in range(50):
            line = bytearray()
            while not line.endswith(b'\n') and len(line) < 255:
                part = remote.recv(1)
                if not part:
                    raise ValueError('missing SSH banner')
                line.extend(part)
            banner.extend(line)
            if line.startswith((b'SSH-2.0-', b'SSH-1.99-')):
                break
        else:
            raise ValueError('not an SSH endpoint')
        frame(conn, b'O', bytes(banner))
        remote.settimeout(None)

        def send_input():
            try:
                # Verify the caller also starts an SSH protocol exchange.
                line = bytearray()
                while not line.endswith(b'\n') and len(line) < 255:
                    line.extend(receive(conn, 1))
                if not line.startswith((b'SSH-2.0-', b'SSH-1.99-')):
                    raise ValueError('not an SSH client')
                remote.sendall(line)
                while data := conn.recv(65536):
                    remote.sendall(data)
                remote.shutdown(socket.SHUT_WR)
            except (OSError, EOFError, ValueError):
                close_quietly(remote)

        threading.Thread(target=send_input, daemon=True).start()
        while data := remote.recv(65536):
            frame(conn, b'O', data)
        frame(conn, b'X', b'0')


def connect_mcp(conn, args):
    """Pipe bytes to one host MCP endpoint listed in the host's own allowlist."""
    if len(args) != 1:
        raise ValueError('mcp takes one server name')
    kind, target = host_mcp_servers()[args[0]]
    if kind == 'unix':
        remote = socket.socket(socket.AF_UNIX)
        remote.settimeout(15)
        remote.connect(target)
    else:
        remote = socket.create_connection(('127.0.0.1', target), timeout=15)
    with remote:
        remote.settimeout(None)

        def send_input():
            try:
                while data := conn.recv(65536):
                    remote.sendall(data)
                remote.shutdown(socket.SHUT_WR)
            except OSError:
                close_quietly(remote)

        threading.Thread(target=send_input, daemon=True).start()
        while data := remote.recv(65536):
            frame(conn, b'O', data)
        frame(conn, b'X', b'0')


def handle(conn):
    process = None
    try:
        size = struct.unpack('!I', receive(conn, 4))[0]
        if size > 65536:
            raise ValueError('request too large')
        request = json.loads(receive(conn, size))
        if not isinstance(request, dict):
            raise ValueError('invalid request')
        tool, args, cwd = request['tool'], request['args'], request['cwd']
        if not isinstance(cwd, str) or not os.path.isabs(cwd):
            raise ValueError('invalid working directory')
        if not isinstance(tool, str) or tool not in TOOLS or not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ValueError('invalid host command')
        if tool == 'connect':
            connect_ssh(conn, args)
            return
        if tool == 'mcp':
            connect_mcp(conn, args)
            return
        binary = shutil.which(tool)
        if tool == 'orca':
            binary = os.environ.get('AI_BOX_ORCA')
            if not binary:
                candidates = list(Path('/mnt/c/Users').glob('*/AppData/Local/Programs/orca/resources/bin/orca.exe'))
                binary = str(candidates[0]) if len(candidates) == 1 else None
            if binary and str(binary).lower().endswith('.exe'):
                # Windows Orca owns projects; translate public Linux path selectors.
                translated = []
                for index, arg in enumerate(args):
                    prefix = 'path:' if arg.startswith('path:/') else ''
                    path = arg[len(prefix):]
                    if (index and args[index - 1] in ('--path', '--worktree', '--repo', '--parent-worktree')
                            and path.startswith('/') and (prefix or args[index - 1] == '--path')):
                        path = subprocess.check_output(['wslpath', '-w', path], text=True).strip()
                        arg = prefix + path
                    translated.append(arg)
                args = translated
        if tool == 'ping':
            args = ping_args(args)
        if tool == 'clipboard':
            if len(args) != 1 or args[0] not in CLIPBOARD_SCRIPTS:
                raise ValueError('clipboard takes set or get')
            binary = shutil.which('powershell.exe') or (WINDOWS_POWERSHELL if os.path.isfile(WINDOWS_POWERSHELL) else None)
            args = ['-NoProfile', '-NonInteractive', '-Command', CLIPBOARD_SCRIPTS[args[0]]]
            cwd = '/mnt/c' if Path('/mnt/c').is_dir() else cwd  # avoids the UNC working-directory warning
        if not binary:
            raise ValueError('host tool unavailable')
        process = subprocess.Popen([binary, *args], cwd=cwd if Path(cwd).is_dir() else os.getcwd(), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        CHILDREN.add(process)
        lock = threading.Lock()

        def output(pipe, kind):
            while data := pipe.read1(65536):
                try:
                    with lock:
                        frame(conn, kind, data)
                except OSError:
                    process.terminate()
                    return

        def input_data():
            try:
                while data := conn.recv(65536):
                    process.stdin.write(data)
                    process.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                process.stdin.close()

        threading.Thread(target=input_data, daemon=True).start()
        readers = [threading.Thread(target=output, args=(process.stdout, b'O')),
                   threading.Thread(target=output, args=(process.stderr, b'E'))]
        for reader in readers:
            reader.start()
        code = process.wait()
        for reader in readers:
            reader.join()
        frame(conn, b'X', str(code if code >= 0 else 128 - code).encode())
    except (OSError, ValueError, KeyError, EOFError, getopt.GetoptError, subprocess.SubprocessError):
        try:
            frame(conn, b'E', b'Host integration failed\n')
            frame(conn, b'X', b'1')
        except OSError:
            pass
    finally:
        if process and process.poll() is None:
            process.terminate()
        if process:
            CHILDREN.discard(process)
        conn.close()


def serve(path):
    def stop(*_):
        for child in list(CHILDREN):
            try:
                child.terminate()
            except ProcessLookupError:
                pass
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    os.umask(0o077)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path + '.pending')
        server.listen(16)
        os.rename(path + '.pending', path)
        while True:
            conn, _ = server.accept()
            # Filesystem access alone is insufficient if the directory was misconfigured.
            _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            if uid != os.getuid():
                conn.close()
                continue
            threading.Thread(target=handle, args=(conn,), daemon=True).start()


def client(path, tool, args):
    if tool == 'ping':
        args = ping_args(args, resolve=True)
    with socket.socket(socket.AF_UNIX) as conn:
        conn.connect(path)
        request = json.dumps(dict(tool=tool, args=args, cwd=os.getcwd())).encode()
        conn.sendall(struct.pack('!I', len(request)) + request)

        def send_input():
            try:
                while data := os.read(0, 65536):
                    conn.sendall(data)
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        threading.Thread(target=send_input, daemon=True).start()
        while True:
            kind = receive(conn, 1)
            data = receive(conn, struct.unpack('!I', receive(conn, 4))[0])
            if kind == b'X':
                return int(data)
            out = sys.stdout.buffer if kind == b'O' else sys.stderr.buffer
            out.write(data)
            out.flush()


if __name__ == '__main__':
    if sys.argv[1:2] == ['--serve']:
        serve(sys.argv[2])
    else:
        tool = {'host-connect': 'connect', 'host-mcp': 'mcp'}.get(Path(sys.argv[0]).name, Path(sys.argv[0]).name)
        raise SystemExit(client('/run/ai-box-host/control.sock', tool, sys.argv[1:]))
