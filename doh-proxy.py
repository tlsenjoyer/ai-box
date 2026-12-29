#!/usr/bin/env python3
"""Minimal local DNS-to-DoH forwarder (RFC 8484) for the gateway resolver.

Runs unprivileged (UID 65534) behind Unbound so all upstream DNS queries traverse
tun0 over HTTPS (TCP 443) and remain gated by the nftables country_allowed lease.
"""
import http.client
import socket
import socketserver
import ssl
import struct
import threading

LISTEN_HOST = '127.0.0.1'
LISTEN_PORT = 5353
UPSTREAMS = ('1.1.1.1', '1.0.0.1')
UPSTREAM_HOST = 'cloudflare-dns.com'
UPSTREAM_PORT = 443
UPSTREAM_PATH = '/dns-query'
TIMEOUT = 4.0
MIN_DNS_LEN = 12
MAX_DNS_LEN = 4096


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPS connection to a literal IPv4 address with SNI and cert verification for a hostname."""

    def __init__(self, ip, hostname, port=443, timeout=TIMEOUT, context=None):
        super().__init__(hostname, port=port, timeout=timeout, context=context)
        self._connect_ip = ip

    def connect(self):
        sock = socket.create_connection((self._connect_ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def servfail_response(query):
    """Build a minimal RFC 1035 SERVFAIL response preserving TXID and RD bit."""
    if len(query) < MIN_DNS_LEN:
        return b''
    txid, flags = struct.unpack('!HH', query[:4])
    resp_flags = 0x8000 | (flags & 0x0100) | 0x0080 | 0x0002  # QR=1, RD copied, RA=1, RCODE=SERVFAIL
    return struct.pack('!HHHHHH', txid, resp_flags, 0, 0, 0, 0)


def query_upstream(query, upstreams=UPSTREAMS, hostname=UPSTREAM_HOST, port=UPSTREAM_PORT,
                   path=UPSTREAM_PATH, timeout=TIMEOUT, context=None):
    """Forward a raw DNS wire-format query over DoH (POST) and return raw wire-format reply."""
    if not (MIN_DNS_LEN <= len(query) <= MAX_DNS_LEN):
        return b''
    if context is None:
        context = ssl.create_default_context()
    headers = {
        'Host': hostname,
        'Content-Type': 'application/dns-message',
        'Accept': 'application/dns-message',
    }
    for ip in upstreams:
        conn = _PinnedHTTPSConnection(ip, hostname, port=port, timeout=timeout, context=context)
        try:
            conn.request('POST', path, body=query, headers=headers)
            resp = conn.getresponse()
            body = resp.read(65536)
            if resp.status == 200 and MIN_DNS_LEN <= len(body) <= 65535 and body[:2] == query[:2]:
                return body
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
    return servfail_response(query)


class _UDPServer(socketserver.ThreadingUDPServer):
    allow_reuse_address = True
    daemon_threads = True


class _TCPServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def _make_udp_handler(resolver):
    class UDPHandler(socketserver.BaseRequestHandler):
        def handle(self):
            data, sock = self.request
            reply = resolver(data)
            if reply:
                sock.sendto(reply, self.client_address)
    return UDPHandler


def _make_tcp_handler(resolver):
    class TCPHandler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(TIMEOUT)
            try:
                hdr = self._recv_exact(2)
                if not hdr:
                    return
                (length,) = struct.unpack('!H', hdr)
                if not (MIN_DNS_LEN <= length <= MAX_DNS_LEN):
                    return
                query = self._recv_exact(length)
                if not query:
                    return
                reply = resolver(query)
                if reply:
                    self.request.sendall(struct.pack('!H', len(reply)) + reply)
            except OSError:
                pass

        def _recv_exact(self, n):
            chunks = []
            remaining = n
            while remaining:
                chunk = self.request.recv(remaining)
                if not chunk:
                    return b''
                chunks.append(chunk)
                remaining -= len(chunk)
            return b''.join(chunks)
    return TCPHandler


def serve(host=LISTEN_HOST, port=LISTEN_PORT, resolver=None):
    context = ssl.create_default_context()
    if resolver is None:
        resolver = lambda q: query_upstream(q, context=context)
    udp = _UDPServer((host, port), _make_udp_handler(resolver))
    tcp = _TCPServer((host, port), _make_tcp_handler(resolver))
    udp_thread = threading.Thread(target=udp.serve_forever, daemon=True)
    tcp_thread = threading.Thread(target=tcp.serve_forever, daemon=True)
    udp_thread.start()
    tcp_thread.start()
    try:
        udp_thread.join()
    finally:
        udp.shutdown()
        tcp.shutdown()
        udp.server_close()
        tcp.server_close()


if __name__ == '__main__':
    serve()
