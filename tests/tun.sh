#!/bin/bash
# Explicit gateway startup check with a deliberately unavailable proxy.
set -euo pipefail
export SOCKS5_PROXY='socks5://test:test@203.0.113.1:1080' EXPECTED_EXIT_COUNTRY='' LANG=nl_NL.UTF-8 LC_ALL=nl_NL.UTF-8
bash /usr/local/bin/entrypoint.sh &
gateway_pid=$!
cleanup() {
    kill "$gateway_pid" 2>/dev/null || true
    wait "$gateway_pid" 2>/dev/null || true
}
trap cleanup EXIT
for ((attempt=0; attempt<50; attempt++)); do
    [[ -f /run/mihomo.pid && -f /run/dns.pid ]] && break
    kill -0 "$gateway_pid"
    sleep 0.1
done
sleep 1
kill -0 "$gateway_pid" "$(cat /run/mihomo.pid)" "$(cat /run/dns.pid)"
test "$(ps -o uid= -p "$(cat /run/mihomo.pid)" | tr -d ' ')" = 65532
test "$(ps -o comm= -p "$(cat /run/mihomo.pid)" | tr -d ' ')" = mihomo
test "$(awk '/^CapEff:/ {print $2}' "/proc/$(cat /run/mihomo.pid)/status")" = 0000000000000000
test -c /dev/net/tun
[[ "$(ip -4 route get 203.0.113.1)" == *' via '*' dev eth0 '* ]]
route=$(ip -4 route get 1.1.1.1)
[[ "$route" == *'dev tun0'* ]]
test "$(cat /proc/sys/net/ipv6/conf/all/disable_ipv6)" = 1
test -r /tmp/locale/nl_NL.UTF-8/LC_CTYPE
LOCPATH=/tmp/locale python3 -c 'import locale; locale.setlocale(locale.LC_ALL, "nl_NL.UTF-8")'
test -f /etc/localtime && test ! -L /etc/localtime
test ! -e /etc/timezone
test "$(TZ=UTC date +%Z)" = UTC
test "$(TZ=Etc/UTC date +%Z)" = UTC
printf 'PASS: gateway starts, unprivileged Mihomo receives the TUN fd, protected route uses TUN, IPv6 disabled, custom locale active\n'
