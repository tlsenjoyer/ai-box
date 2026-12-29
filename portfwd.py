#!/usr/bin/env python3
"""Automatic TCP port forwarding between a profile's network namespace and the host loopback.

`relay` runs inside the gateway: it accepts connections on one service port, reads the two-byte target
port and connects to 127.0.0.1:<port> of the namespace. `bridge` runs on the host for the length of a
session: it keeps one 127.0.0.1 listener on the host per listening port of the namespace, delivering
connections through the relay. About once a second it reads the namespace's socket table from /proc and
asks Docker for details only when that changed. A busy host port is retried later."""
import argparse
import asyncio
import ctypes
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

RELAY_PORT = 17080
SERVICE_PORTS = {53, 5353, RELAY_PORT}  # the resolver, its DoH proxy and the relay itself are never forwarded
POLL_SECONDS = 1.0
# Reachable as 127.0.0.1 inside the namespace. 127.0.0.1%lo is absent on purpose: host-bridge.py marks its
# listeners for the host's own Docker ports that way, and they must never be forwarded back.
FORWARDABLE_ADDRESSES = {'127.0.0.1', '0.0.0.0', '*'}


def listening_ports(ss_output):
    """User-visible TCP ports from `ss -H -ltn` output: reachable on loopback, not a service port."""
    ports = set()
    for line in ss_output.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        address, _, port = fields[3].rpartition(':')
        if address in FORWARDABLE_ADDRESSES and port.isascii() and port.isdigit():
            ports.add(int(port))
    return ports - SERVICE_PORTS


def listening_sockets(pid):
    """Address and inode of each listening TCP socket in the network namespace of a host process.

    Good only for noticing changes: unlike `ss`, /proc does not show which device a socket is bound to."""
    sockets = set()
    for table in ('tcp', 'tcp6'):
        with open(f'/proc/{pid}/net/{table}') as stream:
            next(stream, None)
            for line in stream:
                fields = line.split()
                if fields[3] == '0A':  # TCP_LISTEN
                    sockets.add((table, fields[1], fields[9]))
    return sockets


async def pipe(reader, writer):
    """Copy until EOF, then pass the half-close on; the other direction keeps going."""
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        writer.close()


async def join(client_reader, client_writer, server_reader, server_writer):
    await asyncio.gather(pipe(client_reader, server_writer), pipe(server_reader, client_writer))
    for writer in (client_writer, server_writer):
        writer.close()


async def relay_client(reader, writer):
    try:
        port = int.from_bytes(await asyncio.wait_for(reader.readexactly(2), 5), 'big')
        if not 1 <= port <= 65535 or port in SERVICE_PORTS:
            raise ValueError(port)
        upstream = await asyncio.open_connection('127.0.0.1', port)
    except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError):
        writer.close()
        return
    await join(reader, writer, *upstream)


async def run_relay():
    server = await asyncio.start_server(relay_client, '0.0.0.0', RELAY_PORT)
    async with server:
        await server.serve_forever()


def set_parent_death_signal(signum):
    """Ask the Linux kernel to deliver signum if our parent process dies."""
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl.argtypes = [ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_ulong]
        libc.prctl(1, signum, 0, 0, 0)  # PR_SET_PDEATHSIG = 1
    except (AttributeError, OSError):
        pass


class Bridge:
    def __init__(self, container, state_path, parent_pid=None, skip=()):
        self.container = container
        self.skip = set(skip)  # the profile's own loopback services, such as host MCP listeners
        self.state_path = Path(state_path)
        self.parent_pid = parent_pid
        self.listeners = {}  # port -> asyncio server
        self.waiting = {}  # port -> reason
        self.error = None
        self.gateway_ip = None
        self.gateway_pid = None  # on this host; None while /proc cannot be used
        self.seen = None  # listening_sockets() at the last successful `ss`
        self.wanted = set()
        self.written = None
        self._lock_fd = None

    def try_acquire_lock(self):
        """Claim exclusive leadership for this state_path without blocking."""
        if self._lock_fd is not None:
            return True
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.state_path.with_name(self.state_path.name + '.lock')
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            return False
        self._lock_fd = fd
        return True

    def docker(self, *args):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            raise OSError(result.stderr.strip() or f'docker {args[0]} failed')
        return result.stdout

    def state(self):
        return {'pid': os.getpid(), 'container': self.container, 'forwarded': sorted(self.listeners),
                'waiting': sorted(self.waiting), 'error': self.error}

    def write_state(self):
        data = self.state()
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=f'.{self.state_path.name}.', suffix='.tmp',
                                         dir=self.state_path.parent)
        try:
            with os.fdopen(fd, 'w') as stream:
                json.dump(data, stream)
            os.replace(temporary, self.state_path)
            self.written = data
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    async def deliver(self, port, reader, writer):
        try:
            upstream = await asyncio.open_connection(self.gateway_ip, RELAY_PORT)
            upstream[1].write(port.to_bytes(2, 'big'))
        except OSError:
            writer.close()
            return
        await join(reader, writer, *upstream)

    async def open_listener(self, port):
        async def handler(reader, writer):
            await self.deliver(port, reader, writer)
        try:
            self.listeners[port] = await asyncio.start_server(handler, '127.0.0.1', port)
            self.waiting.pop(port, None)
        except OSError as error:
            self.waiting[port] = error.strerror or 'cannot listen'

    def find_gateway_pid(self):
        """The gateway's main process, if it is visible here: with Docker Desktop it runs in another VM."""
        try:
            pid, container_id = self.docker('inspect', '-f', '{{.State.Pid}} {{.Id}}', self.container).split()
            if container_id in Path(f'/proc/{int(pid)}/cgroup').read_text():
                return int(pid)
        except (OSError, ValueError):
            pass
        return None

    def sockets(self):
        """listening_sockets() of the gateway, or None if /proc cannot tell."""
        if self.gateway_pid is None:
            return None
        try:
            return listening_sockets(self.gateway_pid)
        except (OSError, IndexError):
            self.gateway_pid = None  # the gateway stopped or restarted
            return None

    async def poll(self):
        loop = asyncio.get_running_loop()
        if self.gateway_ip is None:
            self.gateway_ip = (await loop.run_in_executor(None, self.docker, 'inspect', '-f',
                '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', self.container)).strip()
            if not self.gateway_ip:
                self.gateway_ip = None
                raise OSError('gateway has no address yet')
            self.gateway_pid = await loop.run_in_executor(None, self.find_gateway_pid)
        had_pid = self.gateway_pid is not None
        sockets = self.sockets()  # read before `ss`, so a later change is noticed next time
        if sockets is None or sockets != self.seen:
            self.seen = None
            self.wanted = listening_ports(await loop.run_in_executor(
                None, self.docker, 'exec', self.container, 'ss', '-H', '-ltn')) - self.skip
            self.seen = sockets
            if had_pid and self.gateway_pid is None:
                self.gateway_pid = await loop.run_in_executor(None, self.find_gateway_pid)
        wanted = self.wanted
        for port in set(self.listeners) - wanted:
            self.listeners.pop(port).close()
        for port in set(self.waiting) - wanted:
            del self.waiting[port]
        for port in sorted(wanted - set(self.listeners)):
            await self.open_listener(port)

    async def run(self):
        while True:
            if self.parent_pid is not None and os.getppid() != self.parent_pid:
                break
            if self.try_acquire_lock():
                try:
                    await self.poll()
                    self.error = None
                except (OSError, subprocess.SubprocessError) as error:
                    self.error = str(error)
                try:
                    if self.state() != self.written:
                        self.write_state()
                except OSError:
                    pass
            await asyncio.sleep(POLL_SECONDS)

    def close(self):
        for server in self.listeners.values():
            server.close()
        if self._lock_fd is not None:
            try:
                self.state_path.unlink(missing_ok=True)
            finally:
                os.close(self._lock_fd)
                self._lock_fd = None


def run_bridge(container, state_path, parent_pid=None, skip=()):
    bridge = Bridge(container, state_path, parent_pid=parent_pid, skip=skip)
    loop = asyncio.new_event_loop()
    task = loop.create_task(bridge.run())
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(signum, task.cancel)
    if parent_pid is not None:
        set_parent_death_signal(signal.SIGTERM)
        if os.getppid() != parent_pid:
            task.cancel()
    try:
        loop.run_until_complete(task)
    except asyncio.CancelledError:
        pass
    finally:
        bridge.close()
        pending = asyncio.all_tasks(loop)
        for leftover in pending:
            leftover.cancel()

        async def drain():
            await asyncio.gather(*pending, return_exceptions=True)
        loop.run_until_complete(drain())
        loop.close()


def main(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('relay')
    bridge = commands.add_parser('bridge')
    bridge.add_argument('--container', required=True)
    bridge.add_argument('--state', required=True)
    bridge.add_argument('--parent-pid', type=int, default=None)
    bridge.add_argument('--skip', type=int, action='append', default=[], help='a port never to forward')
    args = parser.parse_args(argv[1:])
    if args.command == 'relay':
        asyncio.run(run_relay())
    else:
        run_bridge(args.container, args.state, parent_pid=args.parent_pid, skip=args.skip)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
