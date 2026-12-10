#!/usr/bin/env python3
"""Automatic TCP port forwarding between a profile's network namespace and the host loopback.

`relay` runs inside the gateway: it accepts connections on one service port, reads the two-byte target
port and connects to 127.0.0.1:<port> of the namespace. `bridge` runs on the host for the length of a
session: about once a second it lists the namespace's listening sockets and keeps one 127.0.0.1 listener
on the host per port, delivering connections through the relay. A busy host port is retried later."""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

RELAY_PORT = 17080
SERVICE_PORTS = {53, RELAY_PORT}  # the resolver and the relay itself are never forwarded
POLL_SECONDS = 1.0
FORWARDABLE_ADDRESSES = {'127.0.0.1', '0.0.0.0', '*'}  # reachable as 127.0.0.1 inside the namespace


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


class Bridge:
    def __init__(self, container, state_path):
        self.container = container
        self.state_path = Path(state_path)
        self.listeners = {}  # port -> asyncio server
        self.waiting = {}  # port -> reason
        self.error = None
        self.gateway_ip = None

    def docker(self, *args):
        result = subprocess.run(['docker', *args], capture_output=True, text=True, timeout=10)
        if result.returncode != 0:
            raise OSError(result.stderr.strip() or f'docker {args[0]} failed')
        return result.stdout

    def write_state(self):
        data = {'pid': os.getpid(), 'container': self.container, 'forwarded': sorted(self.listeners),
                'waiting': sorted(self.waiting), 'error': self.error}
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_path.with_name(self.state_path.name + '.tmp')
        temporary.write_text(json.dumps(data))
        temporary.replace(self.state_path)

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

    async def poll(self):
        loop = asyncio.get_running_loop()
        if self.gateway_ip is None:
            self.gateway_ip = (await loop.run_in_executor(None, self.docker, 'inspect', '-f',
                '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}', self.container)).strip()
            if not self.gateway_ip:
                self.gateway_ip = None
                raise OSError('gateway has no address yet')
        wanted = listening_ports(await loop.run_in_executor(None, self.docker, 'exec', self.container,
                                                            'ss', '-H', '-ltn'))
        for port in set(self.listeners) - wanted:
            self.listeners.pop(port).close()
        for port in set(self.waiting) - wanted:
            del self.waiting[port]
        for port in sorted(wanted - set(self.listeners)):
            await self.open_listener(port)

    async def run(self):
        while True:
            try:
                await self.poll()
                self.error = None
            except (OSError, subprocess.SubprocessError) as error:
                self.error = str(error)
            self.write_state()
            await asyncio.sleep(POLL_SECONDS)

    def close(self):
        for server in self.listeners.values():
            server.close()
        self.state_path.unlink(missing_ok=True)


def run_bridge(container, state_path):
    bridge = Bridge(container, state_path)
    loop = asyncio.new_event_loop()
    task = loop.create_task(bridge.run())
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        loop.add_signal_handler(signum, task.cancel)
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
    args = parser.parse_args(argv[1:])
    if args.command == 'relay':
        asyncio.run(run_relay())
    else:
        run_bridge(args.container, args.state)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
