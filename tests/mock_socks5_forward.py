#!/usr/bin/env python3
"""No-auth SOCKS5 relay used to verify Mihomo's intermediate-to-exit dialer chain."""
import select
import socket
import struct


def receive(connection, size):
    data = bytearray()
    while len(data) < size:
        chunk = connection.recv(size - len(data))
        if not chunk:
            raise ConnectionError('unexpected EOF')
        data.extend(chunk)
    return bytes(data)


def relay(client, upstream):
    while True:
        readable, _, _ = select.select((client, upstream), (), ())
        for source in readable:
            target = upstream if source is client else client
            data = source.recv(65536)
            if not data:
                return
            target.sendall(data)


listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(('0.0.0.0', 1080))
listener.listen()
while True:
    client, _ = listener.accept()
    with client:
        version, count = receive(client, 2)
        methods = receive(client, count)
        client.sendall(b'\x05\x00' if version == 5 and b'\x00' in methods else b'\x05\xff')
        version, command, _, address_type = receive(client, 4)
        if version != 5 or command != 1:
            client.sendall(b'\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00')
            continue
        if address_type == 1:
            address = socket.inet_ntoa(receive(client, 4))
        elif address_type == 3:
            length, = receive(client, 1)
            address = receive(client, length).decode()
        else:
            client.sendall(b'\x05\x08\x00\x01\x00\x00\x00\x00\x00\x00')
            continue
        port, = struct.unpack('!H', receive(client, 2))
        print('CONNECT', address, port, flush=True)
        try:
            upstream = socket.create_connection((address, port), timeout=5)
        except OSError:
            client.sendall(b'\x05\x04\x00\x01\x00\x00\x00\x00\x00\x00')
            continue
        with upstream:
            client.sendall(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
            relay(client, upstream)
