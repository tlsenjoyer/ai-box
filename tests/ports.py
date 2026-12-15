#!/usr/bin/env python3
"""Real-Docker checks of automatic port forwarding and host access.

Starts the real gateway image (unreachable SOCKS5 proxy, no credentials), runs servers inside its network
namespace and drives the host bridge exactly as the launcher does. Needs Docker; run separately."""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from portfwd import RELAY_PORT  # noqa: E402
IMAGE = 'ai-box-vpn-gateway'
DOCKER_RUN = [
    '--read-only', '--cap-drop', 'ALL', '--cap-add', 'NET_ADMIN', '--cap-add', 'MKNOD', '--cap-add', 'SETUID',
    '--cap-add', 'SETGID', '--cap-add', 'SETPCAP', '--cap-add', 'CHOWN', '--cap-add', 'NET_BIND_SERVICE',
    '--cap-add', 'KILL', '--device-cgroup-rule', 'c 10:200 rwm', '--security-opt', 'no-new-privileges',
    '--tmpfs', '/run', '--tmpfs', '/tmp', '--sysctl', 'net.ipv6.conf.all.disable_ipv6=1',
    '--sysctl', 'net.ipv6.conf.default.disable_ipv6=1', '--sysctl', 'net.ipv4.ip_unprivileged_port_start=1024',
]
ECHO_SERVER = '''
import socket, sys, threading
host, port = sys.argv[1], int(sys.argv[2])
server = socket.socket()
server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
server.bind((host, port))
server.listen(16)
def serve(conn):
    conn.sendall(b'hello\\n')
    while True:
        data = conn.recv(65536)
        if not data:
            break
        conn.sendall(data)
    conn.sendall(b'bye')
    conn.close()
while True:
    conn, _ = server.accept()
    threading.Thread(target=serve, args=(conn,), daemon=True).start()
'''


def docker(*args, check=True, **kwargs):
    return subprocess.run(['docker', *args], capture_output=True, text=True, check=check, **kwargs)


def free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


def eventually(check, timeout=15, what='condition'):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(f'timed out waiting for {what}')
        time.sleep(0.1)


def listening_on_host(port):
    """Local addresses of the host's listening TCP sockets on this port, from /proc/net/tcp."""
    found = set()
    for line in Path('/proc/net/tcp').read_text().splitlines()[1:]:
        fields = line.split()
        address, local_port = fields[1].split(':')
        if fields[3] == '0A' and int(local_port, 16) == port:
            found.add('.'.join(str(int(address[i:i + 2], 16)) for i in (6, 4, 2, 0)))
    return found


class Gateway:
    def __init__(self, test, host_ports='', router=None):
        self.name = f'ai-box-ports-{uuid.uuid4().hex[:8]}'
        self.tmp = Path(tempfile.mkdtemp(prefix='ai-box-ports.'))
        self.state = self.tmp / 'ports.json'
        command = [IMAGE]
        if router:
            command = ['--entrypoint', 'sh', IMAGE, '-ec',
                       'ip route replace default via "$1" dev eth0; exec /usr/local/bin/entrypoint.sh', 'sh', router]
        docker('run', '-d', '--name', self.name, *DOCKER_RUN,
               '-e', 'SOCKS5_PROXY=socks5://test:test@203.0.113.1:1080', '-e', 'EXPECTED_EXIT_COUNTRY=',
               '-e', f'HOST_PORTS={host_ports}', '-e', 'TZ=UTC', *command)
        test.addCleanup(self.close)
        eventually(lambda: self.exec('test', '-f', '/run/relay.pid', check=False).returncode == 0,
                   what='gateway start')
        eventually(lambda: f':{RELAY_PORT}' in self.exec('ss', '-H', '-ltn').stdout, what='relay listening')
        self.ip = docker('inspect', '-f', '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}',
                         self.name).stdout.strip()
        self.router = self.exec('sh', '-c', "ip -4 route show default dev eth0 | awk 'NR==1 {print $3}'").stdout.strip()
        self.bridge = None

    def exec(self, *args, check=True, **kwargs):
        return docker('exec', self.name, *args, check=check, **kwargs)

    def serve(self, host, port):
        docker('exec', '-d', self.name, 'python3', '-c', ECHO_SERVER, host, str(port))
        eventually(lambda: f'{host}:{port} ' in self.exec('ss', '-H', '-ltn').stdout, what='server listening')

    def stop_servers(self):
        self.exec('pkill', '-f', 'socket.SO_REUSEADDR', check=False)

    def start_bridge(self):
        self.bridge = subprocess.Popen([sys.executable, str(ROOT / 'portfwd.py'), 'bridge',
                                        '--container', self.name, '--state', str(self.state)])

    def forwards(self):
        try:
            return json.loads(self.state.read_text())
        except (FileNotFoundError, ValueError):
            return {'forwarded': [], 'waiting': []}

    def close(self):
        if self.bridge:
            self.bridge.terminate()
            self.bridge.wait(timeout=10)
        docker('rm', '-f', self.name, check=False)
        subprocess.run(['rm', '-rf', str(self.tmp)])


def connect_host(port, timeout=5):
    return socket.create_connection(('127.0.0.1', port), timeout=timeout)


def read_until(conn, marker, timeout=5):
    conn.settimeout(timeout)
    data = b''
    while marker not in data:
        chunk = conn.recv(65536)
        if not chunk:
            break
        data += chunk
    return data


class PortForwarding(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        docker('build', '-q', '-f', str(ROOT / 'Dockerfile.gateway'), '-t', IMAGE, str(ROOT))

    def gateway(self, **kwargs):
        return Gateway(self, **kwargs)

    def test_loopback_and_all_interface_servers_are_forwarded_and_withdrawn(self):
        gw = self.gateway()
        loopback, wildcard = free_port(), free_port()
        gw.start_bridge()
        gw.serve('127.0.0.1', loopback)
        gw.serve('0.0.0.0', wildcard)
        for port in (loopback, wildcard):
            eventually(lambda: port in gw.forwards()['forwarded'], what=f'forward of {port}')
            with connect_host(port) as conn:
                self.assertEqual(read_until(conn, b'hello\n'), b'hello\n')
                conn.sendall(b'ping')
                self.assertEqual(read_until(conn, b'ping'), b'ping')
            # Published on the host loopback only, never on the LAN.
            self.assertEqual(listening_on_host(port), {'127.0.0.1'})
        gw.stop_servers()
        for port in (loopback, wildcard):
            eventually(lambda: not listening_on_host(port), what=f'withdrawal of {port}')
        self.assertEqual(gw.forwards()['forwarded'], [])

    def test_streaming_and_half_close_work_like_websocket(self):
        gw = self.gateway()
        port = free_port()
        gw.start_bridge()
        gw.serve('127.0.0.1', port)
        eventually(lambda: port in gw.forwards()['forwarded'], what='forward')
        payload = os.urandom(1 << 20)
        with connect_host(port, timeout=20) as conn:
            self.assertEqual(read_until(conn, b'hello\n'), b'hello\n')  # server-initiated push
            conn.sendall(payload)
            conn.shutdown(socket.SHUT_WR)
            conn.settimeout(20)
            received = b''
            while chunk := conn.recv(65536):
                received += chunk
        self.assertEqual(received, payload + b'bye')

    def test_busy_host_port_waits_and_is_forwarded_after_release(self):
        gw = self.gateway()
        port = free_port()
        squatter = socket.socket()
        squatter.bind(('127.0.0.1', port))
        squatter.listen(1)
        self.addCleanup(squatter.close)
        gw.start_bridge()
        gw.serve('127.0.0.1', port)
        eventually(lambda: port in gw.forwards()['waiting'], what='waiting entry')
        self.assertNotIn(port, gw.forwards()['forwarded'])
        squatter.close()
        eventually(lambda: port in gw.forwards()['forwarded'], what='automatic forward after release')
        with connect_host(port) as conn:
            self.assertEqual(read_until(conn, b'hello\n'), b'hello\n')
        self.assertEqual(gw.forwards()['waiting'], [])

    def test_service_ports_are_never_forwarded(self):
        gw = self.gateway()
        gw.start_bridge()
        listing = gw.exec('ss', '-H', '-ltn').stdout
        self.assertIn(':53 ', listing)  # the resolver really listens
        self.assertIn(f':{RELAY_PORT} ', listing)
        user_port = free_port()
        gw.serve('127.0.0.1', user_port)
        eventually(lambda: user_port in gw.forwards()['forwarded'], what='control forward')
        state = gw.forwards()
        for service in (53, RELAY_PORT):
            self.assertNotIn(service, state['forwarded'])
            self.assertNotIn(service, state['waiting'])

    def test_relay_port_accepts_only_the_host_address(self):
        gw = self.gateway()
        gw.start_bridge()
        port = free_port()
        gw.serve('127.0.0.1', port)
        eventually(lambda: port in gw.forwards()['forwarded'], what='forward')
        # Positive control: the host reaches the relay through the bridge address.
        with socket.create_connection((gw.ip, RELAY_PORT), timeout=5) as conn:
            conn.sendall(port.to_bytes(2, 'big'))
            self.assertEqual(read_until(conn, b'hello\n'), b'hello\n')
        neighbour = docker('run', '--rm', '--entrypoint', 'python3', IMAGE, '-c',
                           'import socket,sys\n'
                           's=socket.socket(); s.settimeout(3)\n'
                           'try:\n    s.connect((sys.argv[1], int(sys.argv[2])))\nexcept OSError:\n    sys.exit(0)\n'
                           'sys.exit(1)', gw.ip, str(RELAY_PORT), check=False)
        self.assertEqual(neighbour.returncode, 0, 'a neighbouring container reached the relay port')

    def test_host_ports_are_closed_by_default_and_open_only_when_listed(self):
        # A disposable router keeps host firewall policy out of both positive and negative checks.
        listed, unlisted = 8001, 8002
        host = docker('run', '-d', '--entrypoint', 'python3', IMAGE, '-c',
                      'import socket, sys, time; '
                      'servers = [socket.create_server(("", int(p))) for p in sys.argv[1:]]; time.sleep(60)',
                      str(listed), str(unlisted)).stdout.strip()
        self.addCleanup(docker, 'rm', '-f', host)
        router = docker('inspect', '-f', '{{.NetworkSettings.Networks.bridge.IPAddress}}', host).stdout.strip()
        for port in (listed, unlisted):
            eventually(lambda: f':{port} ' in docker('exec', host, 'ss', '-H', '-ltn').stdout,
                       what=f'router listening on {port}')
        probe = ('import socket,sys\ns=socket.socket(); s.settimeout(3)\n'
                 'try:\n    s.connect((sys.argv[1], int(sys.argv[2])))\nexcept OSError:\n    sys.exit(1)')
        closed = self.gateway(router=router)
        self.assertEqual(closed.router, router)
        for port in (listed, unlisted):
            self.assertEqual(closed.exec('python3', '-c', probe, closed.router, str(port), check=False).returncode, 1)
        opened = self.gateway(host_ports=str(listed), router=router)
        self.assertEqual(opened.router, router)
        self.assertEqual(opened.exec('python3', '-c', probe, opened.router, str(listed), check=False).returncode, 0)
        self.assertEqual(opened.exec('python3', '-c', probe, opened.router, str(unlisted), check=False).returncode, 1)

    def test_first_profile_to_take_a_host_port_keeps_it(self):
        first, second = self.gateway(), self.gateway()
        port = free_port()
        first.serve('127.0.0.1', port)
        first.start_bridge()
        eventually(lambda: port in first.forwards()['forwarded'], what='first forward')
        second.serve('127.0.0.1', port)
        second.start_bridge()
        eventually(lambda: port in second.forwards()['waiting'], what='second profile waiting')
        self.assertNotIn(port, second.forwards()['forwarded'])
        with connect_host(port) as conn:  # the host port still belongs to the first profile
            self.assertEqual(read_until(conn, b'hello\n'), b'hello\n')
        first.stop_servers()
        first.bridge.terminate()
        first.bridge.wait(timeout=10)
        eventually(lambda: port in second.forwards()['forwarded'], what='second takes the freed port')

    def test_relay_refuses_service_ports(self):
        gw = self.gateway()
        for service in (53, RELAY_PORT):
            with socket.create_connection((gw.ip, RELAY_PORT), timeout=5) as conn:
                conn.sendall(service.to_bytes(2, 'big') + b'x')
                conn.settimeout(5)
                self.assertEqual(conn.recv(100), b'', f'relay connected to service port {service}')

    def test_bridge_state_is_removed_when_it_stops(self):
        gw = self.gateway()
        gw.start_bridge()
        eventually(gw.state.exists, what='state file')
        gw.bridge.terminate()
        self.assertEqual(gw.bridge.wait(timeout=10), 0, 'the bridge must stop cleanly on SIGTERM')
        self.assertFalse(gw.state.exists())


if __name__ == '__main__':
    unittest.main()
