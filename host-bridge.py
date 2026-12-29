#!/usr/bin/env python3
"""Private Unix-socket transport for the explicitly allowed host tools."""
import base64
import errno
import json
import getopt
import http.client
import io
import ipaddress
import os
from pathlib import Path, PurePosixPath
import re
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid

TOOLS = {'connect', 'ping', 'orca', 'clipboard', 'mcp', 'docker-ports', 'docker-port'}
# Writing through Windows PowerShell, unlike the WSLg X11 clipboard sync, puts copies into Win+V history.
CLIPBOARD_SCRIPTS = {
    'set': '[Console]::InputEncoding = [Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())',
    'get': '[Console]::OutputEncoding = [Text.Encoding]::UTF8; Get-Clipboard -Raw',
    # Base64 PNG for Claude Code's WSL image paste: WSLg syncs only text to the X11 clipboard.
    'image': ('Add-Type -AssemblyName System.Windows.Forms,System.Drawing; '
              '$i = [System.Windows.Forms.Clipboard]::GetImage(); if ($null -eq $i) { exit 1 }; '
              '$ms = New-Object System.IO.MemoryStream; $i.Save($ms, [System.Drawing.Imaging.ImageFormat]::Png); '
              '[Convert]::ToBase64String($ms.ToArray())'),
    # xclip TARGETS for Antigravity CLI's image paste under WSL, where the WSLg X11 clipboard can hang.
    'types': ('Add-Type -AssemblyName System.Windows.Forms; $c = [System.Windows.Forms.Clipboard]; "TARGETS"; '
              'if ($c::ContainsImage()) { "image/png" }; '
              'if ($c::ContainsText()) { "UTF8_STRING"; "text/plain;charset=utf-8" }'),
}
# Only these clipboard calls read standard input; the rest get /dev/null, since Windows PowerShell with
# a redirected standard input waits for its end before exiting.
CLIPBOARD_INPUT = {'set', 'copy'}
# xclip -selection clipboard arguments the bridge serves; others go to the system xclip.
XCLIP_OPERATIONS = {
    (): 'copy', ('-i',): 'copy', ('-in',): 'copy',
    ('-o',): 'text', ('-out',): 'text',
    ('-o', '-t', 'TARGETS'): 'types', ('-t', 'TARGETS', '-o'): 'types',
    ('-out', '-t', 'TARGETS'): 'types', ('-t', 'TARGETS', '-out'): 'types',
    ('-o', '-t', 'image/png'): 'png', ('-t', 'image/png', '-o'): 'png',
    ('-out', '-t', 'image/png'): 'png', ('-t', 'image/png', '-out'): 'png',
}
# The same operations through the fixed Windows PowerShell scripts.
WINDOWS_XCLIP = {'copy': 'set', 'text': 'get', 'types': 'types', 'png': 'image'}
WAYLAND_CLIPBOARD = {
    'copy': ['wl-copy', '--type', 'text/plain;charset=utf-8'],
    'text': ['wl-paste', '--no-newline', '--type', 'text'],
    'types': ['wl-paste', '--list-types'],
    'png': ['wl-paste', '--no-newline', '--type', 'image/png'],
}
WINDOWS_POWERSHELL = '/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe'
CHILDREN = set()
MCP_NAME = re.compile(r'[a-z0-9][a-z0-9_-]{0,63}')
RESERVED_PORTS = {53, 5353, 17080}  # the profile's resolver, its DoH proxy and port-forwarding relay
DOCKER_SOCKET = os.environ.get('AI_BOX_DOCKER_SOCKET', '/var/run/docker.sock')
DOCKER_RETRY_SECONDS = 2  # while the Docker daemon is unavailable
DOCKER_SETTLE_SECONDS = 1  # list again this long after an event, in case the first list was early
DOCKER_REFRESH_SECONDS = 60  # and this often without any event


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
            raise ValueError(f'{path}: {name!r} needs an absolute "unix" path or a "port" other than 53, 5353 and 17080')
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


class Refused(ValueError):
    """A request the bridge rejects with a message the agent can act on."""


BRIDGE_DIR = None
CONTAINER_BRIDGE_DIR = PurePosixPath('/run/ai-box-host')
MAX_COPY = 300 * 1024 * 1024
PASTE_PREFIX = 'orca-paste-'
PASTE_DIR_NAME = 'orca-paste'
PASTE_POLL_INTERVAL = 0.2
FILE_FLAG = re.compile(r'(?:^|-)(?:file|files|path|dir|attach|download)$')  # Drive's --folder is not a path
# A JSON string literal, a Windows drive or WSL UNC path, or an absolute POSIX path.
OUTPUT_PATH = re.compile(r'"(?:[^"\\\n]|\\.)*"'
                         r'|(?<![\w\\])[A-Za-z]:\\[^\r\n"\'<>|*?]*'
                         r'|\\\\wsl(?:\.localhost|\$)\\[^\r\n"\'<>|*?]*'
                         r'|(?<![\w.~:/-])/[^\s"\'<>|]+')


def on_wsl():
    return 'microsoft' in os.uname().release.lower()


def windows_powershell():
    return shutil.which('powershell.exe') or (WINDOWS_POWERSHELL if os.path.isfile(WINDOWS_POWERSHELL) else None)


def orca_binary(environ=os.environ, home=None, wsl=None):
    """The host's Orca CLI: AI_BOX_ORCA, Windows orca.exe under WSL, else the Linux orca-ide."""
    if environ.get('AI_BOX_ORCA'):
        return environ['AI_BOX_ORCA']
    if on_wsl() if wsl is None else wsl:
        # WSL's own orca-ide is a PowerShell wrapper around the same orca.exe; call orca.exe directly.
        candidates = list(Path('/mnt/c/Users').glob('*/AppData/Local/Programs/orca/resources/bin/orca.exe'))
        return str(candidates[0]) if len(candidates) == 1 else None
    # On Linux Orca names its CLI orca-ide: a bare `orca` is usually the GNOME screen reader.
    home = Path(home or Path.home())
    candidates = [shutil.which('orca-ide', path=environ.get('PATH')), home / '.local/bin/orca-ide',
                  *(Path(base, 'resources/bin', name) for base in ('/opt/Orca', '/opt/orca-ide', '/opt/orca')
                    for name in ('orca-ide', 'orca'))]
    return next((str(c) for c in candidates if c and os.path.isfile(c) and os.access(c, os.X_OK)), None)


def mounts(environ=os.environ):
    """[(host_path, container_path)] of the profile's mounted directories, from ai-box."""
    return [(PurePosixPath(host), PurePosixPath(container))
            for host, container, *_ in json.loads(environ.get('AI_BOX_MOUNTS') or '[]')]


def targets_paired_server(args):
    """True when the command goes to a paired Orca server (in WSL here), which sees Linux paths."""
    for index, arg in enumerate(args):
        name, eq, value = arg.partition('=')
        if name not in ('--environment', '--pairing-code'):
            continue
        if not eq:
            value = args[index + 1] if index + 1 < len(args) else ''
        if name == '--pairing-code' or value != 'local':
            return True
    return False


def within(path, base):
    return path == base or base in path.parents


class OrcaPaths:
    """Translate paths between the container and the host's Orca, both ways."""

    def __init__(self, mounts, bridge_dir, windows, distro=None):
        self.mounts = sorted(mounts, key=lambda m: len(str(m[1])), reverse=True)
        self.bridge_dir = bridge_dir
        self.windows = windows
        self.distro = distro or os.environ.get('WSL_DISTRO_NAME', '')
        self.started = time.time()

    # Container -> host, for arguments.
    def host_of(self, container):
        path = PurePosixPath(os.path.normpath(container))
        for host, inside in self.mounts:
            if within(path, inside):
                return host / path.relative_to(inside)
        return None

    def for_orca(self, host):
        if not self.windows:
            return str(host)
        parts = host.parts
        if len(parts) > 2 and parts[1] == 'mnt' and re.fullmatch(r'[a-z]', parts[2]):
            return parts[2].upper() + ':\\' + '\\'.join(parts[3:])
        return '\\\\wsl.localhost\\' + self.distro + str(host).replace('/', '\\')

    def argument(self, value, required):
        prefix = 'path:' if value.startswith('path:/') else ''
        raw = value[len(prefix):]
        if not raw.startswith('/'):
            return value
        host = self.host_of(raw)
        if host is None:
            if required or prefix:
                raise Refused(f'{raw} is not in a mounted directory; Orca runs on the host and cannot see it. '
                              'Put the file in a project directory.')
            return value  # Not a file: an XPath selector, a URL path, page text.
        return prefix + self.for_orca(host)

    def arguments(self, args):
        result = []
        for index, arg in enumerate(args):
            name, eq, value = arg.partition('=')
            if arg.startswith('--') and eq:
                result.append(name + '=' + self.flag_value(args, name, value))
            elif index and args[index - 1].startswith('--') and '=' not in args[index - 1]:
                result.append(self.flag_value(args, args[index - 1], arg))
            else:
                result.append(self.argument(arg, False))
        return result

    def flag_value(self, args, flag, value):
        if FILE_FLAG.search(flag[2:]) and args[:1] != ['cookie']:  # a cookie's --path is a URL path
            return ','.join(self.argument(part, True) for part in value.split(','))
        return self.argument(value, False)

    # Host -> container, for output.
    def host_path(self, text):
        """A host Linux path for a path Orca printed, or None."""
        if re.match(r'[A-Za-z]:\\', text):
            return PurePosixPath('/mnt', text[0].lower(), *filter(None, text[3:].split('\\')))
        match = re.match(r'\\\\wsl(?:\.localhost|\$)\\([^\\]+)(\\.*)?$', text)
        if match:
            if match[1].lower() != self.distro.lower():
                return None
            return PurePosixPath('/', *filter(None, (match[2] or '').split('\\')))
        return PurePosixPath(text) if text.startswith('/') else None

    def container_path(self, host):
        """Where the agent finds a host path: its mount, or a fresh copy in the bridge directory."""
        for mounted, inside in sorted(self.mounts, key=lambda m: len(str(m[0])), reverse=True):
            if within(host, mounted):
                return str(inside / host.relative_to(mounted))
        if not self.bridge_dir or not os.path.isfile(host):
            return None
        files = self.bridge_dir / 'files'
        if within(host, PurePosixPath(files)):
            return str(host)  # Already shared, for example a Hyprland screenshot.
        stat = os.stat(host)
        if stat.st_mtime < self.started - 2:
            return None  # Only files this command produced, not paths it merely mentions.
        if stat.st_size > MAX_COPY:
            raise Refused(f'{host.name} is larger than {MAX_COPY >> 20} MB and was not copied into the container; '
                          'save it into a project directory instead (for example with --path).')
        files.mkdir(exist_ok=True)
        target = files / f'{uuid.uuid4().hex[:8]}-{host.name}'
        shutil.copyfile(host, target)
        # The container mounts this directory at its host path too, so Orca's chat can preview the images
        # the agent opens. Windows Orca cannot open a Linux path either way.
        return str((CONTAINER_BRIDGE_DIR if self.windows else self.bridge_dir) / 'files' / target.name)

    def resolve(self, text):
        """Container path for printed text that names an existing host path, trying shorter prefixes."""
        ends = [len(text)] + [i for i in range(len(text) - 1, 0, -1)
                              if text[i].isspace() or text[i] in ',;)]']
        for end in ends:
            candidate = text[:end].rstrip('.:,;')
            host = self.host_path(candidate)
            if host and os.path.exists(host):
                mapped = self.container_path(host)
                return (mapped, len(candidate)) if mapped else None
        return None

    def output(self, line):
        """(line with host paths replaced, notes for the agent's stderr)."""
        notes = []

        def replace(match):
            token = match[0]
            quoted = token.startswith('"')
            try:
                text = json.loads(token) if quoted else token
                resolved = self.resolve(text) if isinstance(text, str) else None
            except Refused as note:
                notes.append(f'ai-box: {note}\n'.encode())
                return token
            except (ValueError, OSError):
                return token
            if not resolved:
                return token
            replaced = resolved[0] + text[resolved[1]:]
            return json.dumps(replaced, ensure_ascii=False) if quoted else replaced

        text = OUTPUT_PATH.sub(replace, line.decode(errors='surrogateescape'))
        return text.encode(errors='surrogateescape'), b''.join(notes)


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
                raise Refused(f'HTTP proxy {proxy} closed the connection before opening {target}')
            response.extend(part)
        status = response.split(b'\r\n', 1)[0].split()
        if len(status) < 2 or not status[0].startswith(b'HTTP/') or status[1] != b'200':
            raise Refused(f'HTTP proxy {proxy} refused to connect to {target}')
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
    route = f'{host}:{port}' + (f' through HTTP proxy {proxy}' if proxy else '')
    try:
        remote = open_route(host, port, proxy)
    except OSError as error:
        raise Refused(f'cannot connect to {route}: {error.strerror or error}') from error
    with remote:
        # Only SSH endpoints qualify for the direct host exception.
        banner = bytearray()
        for _ in range(50):
            line = bytearray()
            while not line.endswith(b'\n') and len(line) < 255:
                try:
                    part = remote.recv(1)
                except OSError as error:
                    raise Refused(f'no SSH banner from {route}: {error.strerror or error}') from error
                if not part:
                    raise Refused(f'no SSH banner from {route}: connection closed')
                line.extend(part)
            banner.extend(line)
            if line.startswith((b'SSH-2.0-', b'SSH-1.99-')):
                break
        else:
            raise Refused(f'{route} is not an SSH endpoint')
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
    pipe_remote(conn, remote)


class DockerConnection(http.client.HTTPConnection):
    def __init__(self):
        super().__init__('docker', timeout=5)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(self.timeout)
        self.sock.connect(DOCKER_SOCKET)


def docker_ports():
    """TCP ports that running containers publish on the host's 127.0.0.1, minus reserved and blocked ones."""
    connection = DockerConnection()
    try:
        connection.request('GET', '/containers/json')
        response = connection.getresponse()
        if response.status != 200:
            raise OSError(f'Docker API answered {response.status}')
        containers = json.loads(response.read())
    except http.client.HTTPException as error:
        raise OSError('Docker API failed') from error
    finally:
        connection.close()
    blocked = {int(port) for port in os.environ.get('BLOCKED_DOCKER_PORTS', '').replace(',', ' ').split()}
    return {entry['PublicPort'] for container in containers for entry in container.get('Ports') or []
            if entry.get('PublicPort') and entry.get('Type') == 'tcp'
            and entry.get('IP', '') in ('', '0.0.0.0', '127.0.0.1')} - RESERVED_PORTS - blocked


def docker_events():
    """A socket that becomes readable when a container starts or stops, or when Docker goes away."""
    connection = DockerConnection()
    try:
        filters = json.dumps({'type': ['container'], 'event': ['start', 'die']})
        connection.request('GET', '/events?' + urllib.parse.urlencode({'filters': filters}))
        events = connection.sock.dup()  # the HTTP objects close theirs
        try:
            response = connection.getresponse()
            if response.status != 200:
                raise OSError(f'Docker API answered {response.status}')
        except BaseException:
            events.close()
            raise
        return events
    except http.client.HTTPException as error:
        raise OSError('Docker API failed') from error
    finally:
        connection.close()


def stream_docker_ports(conn, args):
    """Send the list of reachable Docker ports, one line per change, until the caller disconnects."""
    if args:
        raise ValueError('docker-ports takes no arguments')
    sent = events = None
    timeout = DOCKER_SETTLE_SECONDS
    try:
        while True:
            try:
                if events is None:
                    events = docker_events()  # before listing, so no change is missed in between
                ports = docker_ports()
            except (OSError, ValueError):
                ports = sent  # a restarting Docker daemon must not close the listeners
                timeout = DOCKER_RETRY_SECONDS
            if ports is not None and ports != sent:
                frame(conn, b'O', (' '.join(map(str, sorted(ports))) + '\n').encode())
                sent = ports
            ready = select.select([conn, *([events] if events else [])], [], [], timeout)[0]
            if conn in ready:
                return
            timeout = DOCKER_REFRESH_SECONDS
            if ready:
                timeout = DOCKER_SETTLE_SECONDS
                try:
                    alive = events.recv(65536)  # what happened does not matter: the list is read again
                except OSError:
                    alive = b''
                if not alive:
                    events.close()
                    events = None
                    if select.select([conn], [], [], DOCKER_RETRY_SECONDS)[0]:
                        return
    finally:
        if events:
            events.close()


def connect_docker_port(conn, args):
    """Pipe bytes to a host port only while a running container publishes it."""
    if len(args) != 1:
        raise ValueError('docker-port takes one port')
    port = parse_port(args[0])
    if port not in docker_ports():
        raise Refused(f'port {port} is not published by a running Docker container or is blocked')
    remote = socket.create_connection(('127.0.0.1', port), timeout=15)
    remote.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    pipe_remote(conn, remote)


def pipe_remote(conn, remote):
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
        if tool == 'docker-ports':
            stream_docker_ports(conn, args)
            return
        if tool == 'docker-port':
            connect_docker_port(conn, args)
            return
        binary = shutil.which(tool)
        paths = None
        if tool == 'orca':
            binary = orca_binary()
            if not binary:
                raise Refused('Orca CLI not found on the host. Install the CLI from the Orca app '
                              'or set AI_BOX_ORCA to its path before starting ai-box.')
            paths = OrcaPaths(mounts(), BRIDGE_DIR, windows=binary.lower().endswith('.exe') and not targets_paired_server(args))
            args = paths.arguments(args)
            if (args[:1] == ['computer'] and len(args) > 1
                    and args[1] in ('list-apps', 'list-windows', 'get-app-state', 'click', 'type-text',
                                    'press-key', 'hotkey', 'scroll')
                    and os.environ.get('HYPRLAND_INSTANCE_SIGNATURE') and not on_wsl()
                    and not targets_paired_server(args) and not os.environ.get('ORCA_PAIRING_CODE')
                    and os.environ.get('ORCA_ENVIRONMENT', '') in ('', 'local')):
                args = ['-I', str(Path(__file__).with_name('hyprland.py')), binary,
                        str(BRIDGE_DIR), str(MAX_COPY), str(BRIDGE_DIR), *args]
                binary = sys.executable
        if tool == 'ping':
            args = ping_args(args)
        wayland = (BRIDGE_DIR / 'wayland-clipboard').exists()
        if tool == 'clipboard' and len(args) == 1 and args[0] in WAYLAND_CLIPBOARD and (wayland or args[0] not in CLIPBOARD_SCRIPTS):
            if not wayland:
                raise Refused('Wayland clipboard unavailable')
            binary, *args = WAYLAND_CLIPBOARD[args[0]]
        elif tool == 'clipboard':
            if len(args) != 1 or args[0] not in CLIPBOARD_SCRIPTS:
                raise ValueError('clipboard takes set, get, image or types')
            binary = windows_powershell()
            # Windows Forms clipboard access needs a single-threaded apartment.
            args = ['-NoProfile', '-NonInteractive', '-Sta', '-Command', CLIPBOARD_SCRIPTS[args[0]]]
            cwd = '/mnt/c' if Path('/mnt/c').is_dir() else cwd  # avoids the UNC working-directory warning
        if not binary:
            raise ValueError('host tool unavailable')
        reads_input = tool != 'clipboard' or request['args'][0] in CLIPBOARD_INPUT
        process = subprocess.Popen([binary, *args], cwd=cwd if Path(cwd).is_dir() else os.getcwd(),
                                   stdin=subprocess.PIPE if reads_input else subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        CHILDREN.add(process)
        lock = threading.Lock()

        def send(kind, data):
            with lock:
                frame(conn, kind, data)

        def send_rewritten(kind, line):
            text, notes = paths.output(line)
            send(kind, text)
            if notes:
                send(b'E', notes)

        def output(pipe, kind):
            pending = b''
            try:
                while data := pipe.read1(65536):
                    if not paths:
                        send(kind, data)
                        continue
                    # Host paths are rewritten per line so streaming commands still stream.
                    pending += data
                    lines = pending.splitlines(keepends=True)
                    pending = lines.pop() if not lines[-1].endswith(b'\n') and len(lines[-1]) < 1 << 20 else b''
                    for line in lines:
                        send_rewritten(kind, line)
                if pending:
                    send_rewritten(kind, pending)
            except OSError:
                process.terminate()

        def input_data():
            try:
                while data := conn.recv(65536):
                    process.stdin.write(data)
                    process.stdin.flush()
            except (OSError, ValueError):
                pass
            finally:
                process.stdin.close()

        if process.stdin:
            threading.Thread(target=input_data, daemon=True).start()
        readers = [threading.Thread(target=output, args=(process.stdout, b'O')),
                   threading.Thread(target=output, args=(process.stderr, b'E'))]
        for reader in readers:
            reader.start()
        code = process.wait()
        for reader in readers:
            reader.join()
        frame(conn, b'X', str(code if code >= 0 else 128 - code).encode())
    except (OSError, ValueError, KeyError, EOFError, getopt.GetoptError, subprocess.SubprocessError) as error:
        try:
            message = f'ai-box: {error}\n' if isinstance(error, Refused) else 'Host integration failed\n'
            frame(conn, b'E', message.encode())
            frame(conn, b'X', b'1')
        except OSError:
            pass
    finally:
        if process and process.poll() is None:
            process.terminate()
        if process:
            CHILDREN.discard(process)
        conn.close()


def _remove_entry(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return
    if stat.S_ISDIR(st.st_mode):
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


def _is_safe_regular(st, uid, max_size):
    return stat.S_ISREG(st.st_mode) and st.st_uid == uid and st.st_size <= max_size


def _materialize_paste_file(src_dir_fd, src_name, dst_path, max_size, uid):
    """Mirror one regular host file into mirror dir by hardlink, falling back to O_NOFOLLOW copy."""
    try:
        src_st = os.lstat(src_name, dir_fd=src_dir_fd)
    except OSError:
        return False
    if not _is_safe_regular(src_st, uid, max_size):
        return False
    try:
        dst_st = os.lstat(dst_path)
    except FileNotFoundError:
        dst_st = None
    except OSError:
        return False
    if dst_st is not None and stat.S_ISREG(dst_st.st_mode):
        if (dst_st.st_dev, dst_st.st_ino) == (src_st.st_dev, src_st.st_ino):
            return True
        if dst_st.st_size == src_st.st_size and dst_st.st_mtime_ns == src_st.st_mtime_ns:
            return True

    tmp_dst = dst_path.parent / f'.tmp.{dst_path.name}.{os.getpid()}'
    _remove_entry(tmp_dst)
    try:
        try:
            link_kwargs = {'src_dir_fd': src_dir_fd} if os.link in os.supports_dir_fd else {}
            if os.link in os.supports_follow_symlinks:
                link_kwargs['follow_symlinks'] = False
            os.link(src_name, tmp_dst, **link_kwargs)
            tmp_st = os.lstat(tmp_dst)
            if not _is_safe_regular(tmp_st, uid, max_size):
                return False
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EMLINK, errno.EACCES, errno.EOPNOTSUPP, errno.ENOSYS):
                return False
            src_fd = None
            dst_fd = None
            try:
                src_fd = os.open(src_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src_dir_fd)
                fd_st = os.fstat(src_fd)
                if not _is_safe_regular(fd_st, uid, max_size):
                    return False
                dst_fd = os.open(tmp_dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                total = 0
                while True:
                    chunk = os.read(src_fd, 65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_size:
                        return False
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(dst_fd, view):]
                if os.utime in os.supports_fd:
                    os.utime(dst_fd, ns=(fd_st.st_atime_ns, fd_st.st_mtime_ns))
            except OSError:
                return False
            finally:
                if src_fd is not None:
                    os.close(src_fd)
                if dst_fd is not None:
                    os.close(dst_fd)
            if os.utime not in os.supports_fd:
                os.utime(tmp_dst, ns=(fd_st.st_atime_ns, fd_st.st_mtime_ns))

        if dst_st is not None and stat.S_ISDIR(dst_st.st_mode):
            shutil.rmtree(dst_path, ignore_errors=True)
        os.replace(tmp_dst, dst_path)
        return True
    except OSError:
        return False
    finally:
        _remove_entry(tmp_dst)


def _prune_entries(directory, keep):
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return
    for entry in entries:
        if entry.name not in keep:
            _remove_entry(directory / entry.name)


def sync_orca_paste(source_dir, mirror_dir, max_size=MAX_COPY, uid=None):
    """Mirror safe orca-paste-* files and 1-level dirs from source_dir into mirror_dir."""
    source_dir = Path(source_dir)
    mirror_dir = Path(mirror_dir)
    uid = os.getuid() if uid is None else uid
    mirror_dir.mkdir(parents=True, exist_ok=True)
    valid = set()
    try:
        source_fd = os.open(source_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return
    try:
        try:
            names = [entry.name for entry in os.scandir(source_fd) if entry.name.startswith(PASTE_PREFIX)]
        except OSError:
            return
        for name in names:
            dst = mirror_dir / name
            try:
                st = os.lstat(name, dir_fd=source_fd)
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                if _materialize_paste_file(source_fd, name, dst, max_size, uid):
                    valid.add(name)
            elif stat.S_ISDIR(st.st_mode) and st.st_uid == uid:
                try:
                    sub_fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=source_fd)
                except OSError:
                    continue
                try:
                    sub_st = os.fstat(sub_fd)
                    if not stat.S_ISDIR(sub_st.st_mode) or sub_st.st_uid != uid:
                        continue
                    try:
                        dst_st = os.lstat(dst)
                    except FileNotFoundError:
                        dst_st = None
                    except OSError:
                        continue
                    if dst_st is not None and not stat.S_ISDIR(dst_st.st_mode):
                        _remove_entry(dst)
                    try:
                        dst.mkdir(exist_ok=True)
                        child_names = [child.name for child in os.scandir(sub_fd)]
                    except OSError:
                        continue
                    child_valid = set()
                    for child_name in child_names:
                        if _materialize_paste_file(sub_fd, child_name, dst / child_name, max_size, uid):
                            child_valid.add(child_name)
                finally:
                    os.close(sub_fd)
                if not child_valid:
                    _remove_entry(dst)
                    continue
                _prune_entries(dst, child_valid)
                valid.add(name)
    finally:
        os.close(source_fd)
    _prune_entries(mirror_dir, valid)


def watch_orca_paste(source_dir, mirror_dir, stop_event, interval=PASTE_POLL_INTERVAL):
    """Continuously mirror host orca-paste-* entries until stop_event is set."""
    while not stop_event.wait(interval):
        try:
            sync_orca_paste(source_dir, mirror_dir)
        except OSError:
            pass


def sync_paste_links(mirror_dir, target_dir):
    """Maintain target_dir/orca-paste-* symlinks pointing into mirror_dir."""
    mirror_dir = Path(os.path.normpath(mirror_dir))
    target_dir = Path(os.path.normpath(target_dir))
    mirror_prefix = str(mirror_dir) + os.sep
    present = set()
    try:
        mirror_entries = list(os.scandir(mirror_dir))
    except OSError:
        mirror_entries = []
    for entry in mirror_entries:
        if not entry.name.startswith(PASTE_PREFIX):
            continue
        present.add(entry.name)
        src = str(mirror_dir / entry.name)
        dst = target_dir / entry.name
        try:
            if not os.path.lexists(dst):
                os.symlink(src, dst)
            elif os.path.islink(dst):
                current = os.readlink(dst)
                if current.startswith(mirror_prefix) and current != src:
                    tmp_link = target_dir / f'.tmp.paste.{os.getpid()}.{uuid.uuid4().hex[:8]}'
                    try:
                        os.symlink(src, tmp_link)
                        os.replace(tmp_link, dst)
                    finally:
                        try:
                            tmp_link.unlink()
                        except FileNotFoundError:
                            pass
        except OSError:
            pass
    try:
        target_entries = list(os.scandir(target_dir))
    except OSError:
        return
    for entry in target_entries:
        if not entry.name.startswith(PASTE_PREFIX) or entry.name in present:
            continue
        dst = target_dir / entry.name
        try:
            if os.path.islink(dst) and os.readlink(dst).startswith(mirror_prefix):
                dst.unlink()
        except OSError:
            pass


def watch_paste_links(mirror_dir, target_dir, interval=PASTE_POLL_INTERVAL):
    """Continuously sync container /tmp/orca-paste-* symlinks until signalled."""
    stop_event = threading.Event()

    def stop(*_):
        stop_event.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    sync_paste_links(mirror_dir, target_dir)
    while not stop_event.wait(interval):
        sync_paste_links(mirror_dir, target_dir)


def serve(path):
    stop_event = threading.Event()

    def stop(*_):
        stop_event.set()
        for child in list(CHILDREN):
            try:
                child.terminate()
            except ProcessLookupError:
                pass
        raise SystemExit(0)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    global BRIDGE_DIR
    BRIDGE_DIR = Path(path).parent
    os.umask(0o077)
    paste_source = Path(tempfile.gettempdir())
    paste_mirror = BRIDGE_DIR / PASTE_DIR_NAME
    sync_orca_paste(paste_source, paste_mirror)
    threading.Thread(target=watch_orca_paste, args=(paste_source, paste_mirror, stop_event), daemon=True).start()
    if not on_wsl() and os.environ.get('WAYLAND_DISPLAY') and shutil.which('wl-copy') and shutil.which('wl-paste'):
        (BRIDGE_DIR / 'wayland-clipboard').touch()
    if on_wsl() and windows_powershell():
        # The WSLg X11 clipboard carries no images and can stop answering, so xclip goes to Windows.
        (BRIDGE_DIR / 'windows-clipboard').touch()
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


def xclip_operation(args):
    """Return the bridged clipboard operation for xclip -selection clipboard, or None."""
    for i in range(len(args) - 1):
        if args[i] == '-selection' and args[i + 1] == 'clipboard':
            return XCLIP_OPERATIONS.get(tuple(args[:i] + args[i + 2:]))
    return None


def client(path, tool, args):
    if tool == 'xclip':
        # Claude Code also writes PRIMARY. Leave it and other X11 operations to xclip.
        operation = xclip_operation(args)
        if operation and Path(path).with_name('wayland-clipboard').exists():
            tool, args = 'clipboard', [operation]
        elif operation and Path(path).with_name('windows-clipboard').exists():
            return windows_xclip(path, operation)
        else:
            os.execv('/usr/bin/xclip', ['xclip', *args])
    if tool == 'ping':
        args = ping_args(args, resolve=True)
    send_stdin = tool != 'clipboard' or (len(args) == 1 and args[0] in CLIPBOARD_INPUT)
    return request_tool(path, tool, args, send_stdin=send_stdin)


def windows_xclip(path, operation):
    """Serve an xclip clipboard call from the Windows PowerShell scripts, converting to what xclip prints."""
    output = io.BytesIO()
    pwsh_op = WINDOWS_XCLIP[operation]
    code = request_tool(path, 'clipboard', [pwsh_op], stdout=output, send_stdin=pwsh_op in CLIPBOARD_INPUT)
    data = output.getvalue()
    if operation == 'png':
        if code == 0 and data.strip():
            try:
                decoded = base64.b64decode(data)
            except ValueError:
                decoded = b''
            if decoded:
                sys.stdout.buffer.write(decoded)
                sys.stdout.buffer.flush()
                return 0
        sys.stderr.write('Error: target image/png not available\n')
        return 1
    if operation in ('text', 'types'):
        # PowerShell ends its output with CRLF and writes CRLF line breaks.
        data = data.removesuffix(b'\r\n') if operation == 'text' else data
        data = data.replace(b'\r\n', b'\n')
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return code


def request_tool(path, tool, args, stdout=None, send_stdin=True):
    stdout = stdout or sys.stdout.buffer
    with open_request(path, tool, args) as conn:
        def send_input():
            try:
                while data := os.read(0, 65536):
                    conn.sendall(data)
                conn.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        if send_stdin:
            threading.Thread(target=send_input, daemon=True).start()
        else:
            conn.shutdown(socket.SHUT_WR)
        while True:
            kind, data = read_frame(conn)
            if kind == b'X':
                return int(data)
            out = stdout if kind == b'O' else sys.stderr.buffer
            out.write(data)
            out.flush()


def open_request(path, tool, args):
    conn = socket.socket(socket.AF_UNIX)
    try:
        conn.connect(path)
        request = json.dumps(dict(tool=tool, args=args, cwd=os.getcwd())).encode()
        conn.sendall(struct.pack('!I', len(request)) + request)
    except BaseException:
        conn.close()
        raise
    return conn


def read_frame(conn):
    kind = receive(conn, 1)
    return kind, receive(conn, struct.unpack('!I', receive(conn, 4))[0])


def forward_docker_client(path, port, local):
    """Join one local connection to the host's Docker port through the bridge."""
    try:
        with local, open_request(path, 'docker-port', [str(port)]) as conn:
            def send_input():
                try:
                    while data := local.recv(65536):
                        conn.sendall(data)
                    conn.shutdown(socket.SHUT_WR)
                except OSError:
                    close_quietly(conn)

            threading.Thread(target=send_input, daemon=True).start()
            try:
                while True:
                    kind, data = read_frame(conn)
                    if kind == b'X':
                        break
                    if kind == b'O':
                        local.sendall(data)
            finally:
                close_quietly(local)  # wakes send_input
    except (OSError, EOFError):
        pass


def open_docker_listener(port):
    """Listen on 127.0.0.1:port bound to the `lo` device.

    `ss` then shows 127.0.0.1%lo, which portfwd.py does not forward. Otherwise it would take the port on the
    host when the container stops, and the next `docker run -p` would fail."""
    listener = socket.socket()
    try:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, b'lo\0')
        listener.bind(('127.0.0.1', port))
        listener.listen(128)
        listener.setblocking(False)
    except OSError:
        listener.close()
        raise
    return listener


def serve_docker_ports(path):
    """Keep one loopback listener per Docker port of the host, following containers as they start and stop.

    A port already in use here stays with its owner (the agent's own server or another session of this
    profile) and is retried."""
    listeners = {}
    while True:
        try:
            with open_request(path, 'docker-ports', []) as conn:
                wanted = set()
                while True:
                    for port in set(listeners) - wanted:
                        listeners.pop(port).close()
                    for port in wanted - set(listeners):
                        try:
                            listeners[port] = open_docker_listener(port)
                        except OSError:
                            pass  # in use, or below 1024
                    ports = {listener: port for port, listener in listeners.items()}
                    for ready in select.select([conn, *ports], [], [], 1)[0]:
                        if ready is conn:
                            kind, data = read_frame(conn)
                            if kind == b'X':
                                raise OSError('host bridge refused docker-ports')
                            if kind == b'O':
                                wanted = {int(port) for port in data.split()}
                            continue
                        try:
                            local, _ = ready.accept()
                        except OSError:
                            continue
                        local.setblocking(True)
                        local.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        threading.Thread(target=forward_docker_client, args=(path, ports[ready], local),
                                         daemon=True).start()
        except (OSError, EOFError, ValueError):
            time.sleep(2)


if __name__ == '__main__':
    if sys.argv[1:2] == ['--serve']:
        serve(sys.argv[2])
    elif sys.argv[1:2] == ['--docker-ports']:
        serve_docker_ports(sys.argv[2] if len(sys.argv) > 2 else '/run/ai-box-host/control.sock')
    elif sys.argv[1:2] in (['--sync-paste-once'], ['--sync-paste']):
        mirror_arg = sys.argv[2] if len(sys.argv) > 2 else str(CONTAINER_BRIDGE_DIR / PASTE_DIR_NAME)
        target_arg = sys.argv[3] if len(sys.argv) > 3 else '/tmp'
        if sys.argv[1] == '--sync-paste-once':
            sync_paste_links(mirror_arg, target_arg)
        else:
            watch_paste_links(mirror_arg, target_arg)
    else:
        tool = {'host-connect': 'connect', 'host-mcp': 'mcp'}.get(Path(sys.argv[0]).name, Path(sys.argv[0]).name)
        raise SystemExit(client('/run/ai-box-host/control.sock', tool, sys.argv[1:]))
