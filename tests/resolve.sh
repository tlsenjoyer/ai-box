#!/bin/bash
# Runs inside the gateway image with NET_ADMIN/NET_RAW. A proxy host name without a
# launcher-resolved address must stop the gateway before any packet leaves it.
set -euo pipefail
# Positive control: the capture must see a deliberately generated packet.
timeout 4 tcpdump -Z root -p -n -l -i eth0 -Q out 'ip and dst host 192.0.2.1' > /tmp/positive-capture 2>/tmp/positive-stats &
positive_pid=$!
sleep 1
python3 -c '
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.sendto(b"control", ("192.0.2.1", 9))
'
wait "$positive_pid" || test "$?" = 124
grep -q '192.0.2.1' /tmp/positive-capture
# Capture everything the gateway startup emits while it must fail.
timeout 8 tcpdump -Z root -p -n -l -i eth0 -Q out 'ip' > /tmp/capture 2>/tmp/capture-stats &
capture_pid=$!
sleep 1
status=0
SOCKS5_PROXY='socks5://test:test@proxy.example:1080' DEV_PORTS=3000 EXPECTED_EXIT_COUNTRY= \
    bash /usr/local/bin/entrypoint.sh 2>/tmp/stderr || status=$?
test "$status" -ne 0
grep -q 'launcher' /tmp/stderr
sleep 1
wait "$capture_pid" || test "$?" = 124
grep -q 'listening on eth0' /tmp/capture-stats
grep -q '^0 packets dropped by kernel' /tmp/capture-stats
if grep -q '[^[:space:]]' /tmp/capture; then
    echo 'FAIL: gateway emitted packets without a resolved address'; exit 1
fi
if nft list table inet claude_guard >/dev/null 2>&1; then
    echo 'FAIL: firewall was installed for an unresolved proxy'; exit 1
fi
echo 'PASS: unresolved proxy name stops the gateway before the firewall; positive-control capture works; captured=0'
