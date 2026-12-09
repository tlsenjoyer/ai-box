#!/bin/bash
# Explicit gateway startup check with a deliberately unavailable proxy.
set -euo pipefail
export SOCKS5_PROXY='socks5://test:test@203.0.113.1:1080' EXPECTED_EXIT_COUNTRY='' DEV_PORTS=3000,5173,8000
bash /usr/local/bin/entrypoint.sh &
gateway_pid=$!
cleanup() {
    kill "$gateway_pid" 2>/dev/null || true
    wait "$gateway_pid" 2>/dev/null || true
}
trap cleanup EXIT
for ((attempt=0; attempt<50; attempt++)); do
    [[ -f /run/tunnel.pid && -f /run/dns.pid ]] && break
    kill -0 "$gateway_pid"
    sleep 0.1
done
sleep 1
kill -0 "$gateway_pid" "$(cat /run/tunnel.pid)" "$(cat /run/dns.pid)"
test "$(ps -o uid= -p "$(cat /run/tunnel.pid)" | tr -d ' ')" = 65532
test -c /dev/net/tun
route=$(ip -4 route get 1.1.1.1)
[[ "$route" == *'dev tun0'* ]]
test "$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6)" = 1
printf 'PASS: gateway starts, TUN device bootstrapped, unprivileged tunnel alive, protected route uses TUN, IPv6 disabled\n'
