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
        self.bridge = self.host_bridge = self.docker_listener = None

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

    def start_docker_ports(self, blocked=''):
        """The host bridge plus the agent-side listeners, unprivileged and in the gateway's namespace."""
        self.host_bridge = subprocess.Popen(
            [sys.executable, str(ROOT / 'host-bridge.py'), '--serve', str(self.tmp / 'control.sock')],
            env={**os.environ, 'BLOCKED_DOCKER_PORTS': blocked})
        eventually((self.tmp / 'control.sock').is_socket, what='host bridge')
        self.docker_listener = f'{self.name}-agent'
        docker('run', '-d', '--name', self.docker_listener, '--network', f'container:{self.name}',
               '--user', str(os.getuid()), '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
               '-v', f'{self.tmp}:/run/ai-box-host:ro', '-v', f'{ROOT}/host-bridge.py:/host-bridge.py:ro',
               '--entrypoint', 'python3', IMAGE, '/host-bridge.py', '--docker-ports')

    def ask(self, port, payload=b''):
        """What a client inside the profile gets from localhost:port, or None if the connection is refused."""
        result = self.exec('python3', '-c',
                           'import socket,sys\n'
                           'try: s=socket.create_connection(("127.0.0.1", int(sys.argv[1])), 5)\n'
                           'except ConnectionRefusedError: sys.exit(3)\n'
                           's.sendall(sys.argv[2].encode()*1000); s.shutdown(socket.SHUT_WR)\n'
                           'out=b""\n'
                           'while data:=s.recv(65536): out+=data\n'
                           'sys.stdout.write(out.decode())', str(port), payload.decode(), check=False)
        if result.returncode not in (0, 3):
            raise AssertionError(result.stderr)
        return result.stdout.encode() if result.returncode == 0 else None

    def forwards(self):
        try:
            return json.loads(self.state.read_text())
        except (FileNotFoundError, ValueError):
            return {'forwarded': [], 'waiting': []}

    def close(self):
        if self.bridge:
            self.bridge.terminate()
            self.bridge.wait(timeout=10)
        if self.docker_listener:
            docker('rm', '-f', self.docker_listener, check=False)
        if self.host_bridge:
            self.host_bridge.terminate()
            self.host_bridge.wait(timeout=10)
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
        for service in (53, 5353, RELAY_PORT):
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

    def publish(self, port):
        container = docker('run', '-d', '-p', f'127.0.0.1:{port}:8000', '--entrypoint', 'python3', IMAGE,
                           '-c', ECHO_SERVER, '0.0.0.0', '8000').stdout.strip()
        self.addCleanup(docker, 'rm', '-f', container, check=False)
        return container

    def test_docker_ports_answer_on_localhost_and_leave_the_host_port_free(self):
        gw = self.gateway()
        port, blocked, plain = free_port(), free_port(), free_port()
        host_only = socket.create_server(('127.0.0.1', plain))
        self.addCleanup(host_only.close)
        gw.start_bridge()
        gw.start_docker_ports(blocked=str(blocked))
        self.publish(blocked)
        expected = b'hello\n' + b'ping' * 1000 + b'bye'
        for _ in range(3):  # a stopped container frees the port, so the next `docker run -p` can take it
            container = self.publish(port)
            eventually(lambda: gw.ask(port, b'ping') == expected, what='Docker port on localhost')
            time.sleep(1.5)  # at least one forwarder poll while the listener is open
            docker('rm', '-f', container)
        eventually(lambda: gw.ask(port) is None, what='listener withdrawal')
        self.assertIsNone(gw.ask(blocked))
        self.assertIsNone(gw.ask(plain))
        self.assertEqual((gw.forwards()['forwarded'], gw.forwards()['waiting']), ([], []))

    def test_own_server_wins_over_a_docker_port(self):
        gw = self.gateway()
        port, control = free_port(), free_port()
        docker('exec', '-d', gw.name, 'python3', '-c', ECHO_SERVER.replace('hello', 'own'), '127.0.0.1', str(port))
        eventually(lambda: gw.ask(port) == b'own\nbye', what='own server')
        gw.start_docker_ports()
        self.publish(port)
        self.publish(control)
        eventually(lambda: gw.ask(control) == b'hello\nbye', what='control Docker port')
        self.assertEqual(gw.ask(port), b'own\nbye')

    def test_idle_bridge_leaves_docker_alone(self):
        gw = self.gateway()
        port = free_port()
        gw.serve('127.0.0.1', port)
        gw.start_bridge()
        eventually(lambda: port in gw.forwards()['forwarded'], what='forward')
        time.sleep(1.5)
        start = time.time()
        time.sleep(4)
        events = docker('events', '--since', f'{start:.3f}', '--until', f'{time.time():.3f}',
                        '--filter', f'container={gw.name}', '--format', '{{.Action}}').stdout.splitlines()
        self.assertEqual([event for event in events if ' ss ' in event], [])

    def test_relay_refuses_service_ports(self):
        gw = self.gateway()
        for service in (53, 5353, RELAY_PORT):
            with socket.create_connection((gw.ip, RELAY_PORT), timeout=5) as conn:
                conn.sendall(service.to_bytes(2, 'big') + b'x')
                conn.settimeout(2)  # under the DoH proxy's own 4 s, or forwarding to it would pass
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
