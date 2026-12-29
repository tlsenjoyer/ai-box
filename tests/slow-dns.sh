#!/bin/bash
# Runs inside the gateway image: DNS-over-HTTPS through a distant proxy takes about a second, and the
# resolver must wait for that answer instead of sending the same query again.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test EXPECTED_EXIT_COUNTRY=
python3 /usr/local/bin/gateway-config.py
# Stands in for doh-proxy.py: logs every query and answers 192.0.2.7 one second later.
python3 - >/tmp/upstream.log <<'PY' &
import socket, struct, threading
server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
server.bind(('127.0.0.1', 5353))
def answer(query, peer):
    question = query[12:query.index(0, 12) + 5]
    server.sendto(query[:2] + struct.pack('!HHHHH', 0x8180, 1, 1, 0, 0) + question
                  + struct.pack('!HHHIH4B', 0xc00c, 1, 1, 60, 4, 192, 0, 2, 7), peer)
while True:
    query, peer = server.recvfrom(4096)
    print('query', flush=True)
    threading.Timer(1, answer, (query, peer)).start()
PY
upstream=$!
unbound -d -c /etc/unbound/gateway.conf >/dev/null 2>&1 &
resolver=$!
trap 'kill "$resolver" "$upstream" 2>/dev/null || true' EXIT
for ((attempt=0; attempt<50; attempt++)); do
    dig +time=1 +tries=1 @127.0.0.1 localhost A >/dev/null 2>&1 && break
    sleep 0.1
done
test "$(dig +time=8 +tries=1 +short @127.0.0.1 example.com A)" = 192.0.2.7 || { echo 'FAIL: no answer'; exit 1; }
sent=$(wc -l </tmp/upstream.log)
test "$sent" = 1 || { echo "FAIL: one lookup sent $sent upstream queries"; exit 1; }
echo 'PASS: a one-second upstream answer is awaited, with one upstream query per lookup'
