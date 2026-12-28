#!/bin/bash
# Runs inside the gateway image with NET_ADMIN/CHOWN/NET_RAW; no TUN or real secrets.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test EXPECTED_EXIT_COUNTRY=
sed '/# Keep the original route/,$d' /usr/local/bin/entrypoint.sh > /tmp/install-firewall
bash /tmp/install-firewall
# Prove the capture sees a permitted SYN before testing absence of traffic.
nft insert rule inet ai_guard output meta skuid 65532 ip daddr 1.1.1.1 tcp dport 9 accept
timeout 3 tcpdump -Z root -p -n -l -i eth0 -Q out 'ip and dst host 1.1.1.1 and tcp dst port 9' > /tmp/positive-capture 2>/tmp/positive-stats &
positive_pid=$!
sleep 1
setpriv --reuid=65532 --regid=65532 --clear-groups python3 -c '
import socket
s=socket.socket()
s.settimeout(1)
try: s.connect(("1.1.1.1",9))
except OSError: pass
s.close()
'
wait "$positive_pid" || test "$?" = 124
grep -q '1.1.1.1.9' /tmp/positive-capture
grep -q '^0 packets dropped by kernel' /tmp/positive-stats
# Reapply closes the test-only exception and validates the restart transaction.
bash /tmp/install-firewall
unbound-checkconf /etc/unbound/gateway.conf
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
if grep -q '[^[:space:]]' /tmp/capture; then
    echo 'FAIL: captured direct traffic'; exit 1
fi
nft -j list chain inet ai_guard output | python3 -c '
import json,sys
rules=json.load(sys.stdin)["nftables"]
assert any(any("drop" in e for e in r.get("rule",{}).get("expr",[])) and any(e.get("counter",{}).get("packets",0)>0 for e in r.get("rule",{}).get("expr",[])) for r in rules)
'
ip link add tun0 type dummy
ip link set tun0 up
ip route add 8.8.8.8/32 dev tun0 src "$(ip -4 -o addr show eth0 | awk '{split($4,a,"/");print a[1]}')"
timeout 4 tcpdump -Z root -p -n -l -i tun0 -Q out 'tcp dst port 443' >/tmp/tun-capture 2>/tmp/tun-stats &
capture_pid=$!
sleep 1
for uid in 1000 65532; do
    port=3900
    [[ $uid != 65532 ]] || port=65432
    setpriv --reuid="$uid" --regid="$uid" --clear-groups curl --noproxy '*' -s --local-port "$port" --max-time 1 https://8.8.8.8/ || true
done
wait "$capture_pid" || test "$?" = 124
grep -q '\.65432 >' /tmp/tun-capture
! grep -q '\.3900 >' /tmp/tun-capture || exit 1
echo 'PASS: positive-control SYN observed; nft install/reapply, direct TCP/UDP and Docker DNS blocked; captured=0; capture drops=0; firewall drop counter increased'
