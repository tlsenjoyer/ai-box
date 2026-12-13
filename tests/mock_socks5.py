#!/usr/bin/env python3
"""Minimal authenticated SOCKS5 endpoint for the real Docker gateway check."""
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


listener = socket.socket()
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(('0.0.0.0', 1080))
listener.listen()
while True:
    client, peer = listener.accept()
    print('accepted', peer[0], flush=True)
    with client:
        version, count = receive(client, 2)
        methods = receive(client, count)
        client.sendall(b'\x05\x02' if version == 5 and b'\x02' in methods else b'\x05\xff')
        version, length = receive(client, 2)
        username = receive(client, length)
        length, = receive(client, 1)
        password = receive(client, length)
        if (version, username, password) != (1, b'test', b'test'):
            client.sendall(b'\x01\x01')
            continue
        client.sendall(b'\x01\x00')
        if not client.recv(1, socket.MSG_PEEK):
            continue  # --check verifies authentication before checking DNS via TUN.
        version, command, _, address_type = receive(client, 4)
        if address_type == 1:
            address = socket.inet_ntoa(receive(client, 4))
        elif address_type == 3:
            length, = receive(client, 1)
            address = receive(client, length).decode()
        else:
            raise ValueError('unexpected SOCKS address type')
        port, = struct.unpack('!H', receive(client, 2))
        print('request', version, command, address, port, flush=True)
        if (version, command, address, port) != (5, 1, '203.0.113.9', 80):
            client.sendall(b'\x05\x04\x00\x01\x00\x00\x00\x00\x00\x00')
            continue
        client.sendall(b'\x05\x00\x00\x01\x00\x00\x00\x00\x00\x00')
        receive(client, 1)
        client.sendall(b'HTTP/1.1 200 OK\r\nContent-Length: 10\r\nConnection: close\r\n\r\nvia-mihomo')
