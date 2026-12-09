#!/bin/bash
# Runs inside the gateway image with NET_ADMIN/CHOWN/NET_RAW; no TUN or real secrets.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test
sed '/# Keep the original route/,$d' /usr/local/bin/entrypoint.sh > /tmp/install-firewall
bash /tmp/install-firewall
# Reapply in the same namespace to validate the restart transaction as well.
bash /tmp/install-firewall
unbound-checkconf /etc/unbound/claude.conf
# Capture only destination IP metadata, never SOCKS payload.
timeout 8 tcpdump -Z root -p -n -l -i eth0 -Q out 'ip and dst host 1.1.1.1' > /tmp/capture 2>/tmp/capture-stats &
capture_pid=$!
sleep 1
if curl --noproxy '*' -sS --max-time 2 https://1.1.1.1/cdn-cgi/trace >/dev/null 2>&1; then
    echo 'FAIL: direct TCP succeeded'; exit 1
fi
python3 - <<'PY'
import socket
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
try:
    s.sendto(b'offline-test', ('1.1.1.1', 443))
except PermissionError:
    pass  # Local OUTPUT rejection is also an expected blocked result.
PY
if dig +time=1 +tries=1 @127.0.0.11 example.com >/dev/null 2>&1; then
    echo 'FAIL: Docker DNS bypass'; exit 1
fi
wait "$capture_pid" || test "$?" = 124
cat /tmp/capture-stats
grep -q 'listening on eth0' /tmp/capture-stats
grep -q '^0 packets dropped by kernel' /tmp/capture-stats
! grep -q '[^[:space:]]' /tmp/capture
nft -j list chain inet claude_guard output | python3 -c '
import json,sys
rules=json.load(sys.stdin)["nftables"]
assert any(any("drop" in e for e in r.get("rule",{}).get("expr",[])) and any(e.get("counter",{}).get("packets",0)>0 for e in r.get("rule",{}).get("expr",[])) for r in rules)
'
echo 'PASS: nft install/reapply, direct TCP/UDP and Docker DNS blocked; captured=0; capture drops=0; firewall drop counter increased'
