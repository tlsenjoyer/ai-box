#!/bin/bash
set -euo pipefail
umask 077
# shellcheck source=ensure-locale.sh
source /usr/local/bin/ensure-locale.sh
ensure_locale /tmp/locale
python3 /usr/local/bin/country-guard.py --validate
if [[ ${AI_BOX_DETECT_TZ:-} == 1 ]]; then
    export AI_BOX_CHECK=1
fi
python3 /usr/local/bin/gateway-config.py
read -r proxy_ip proxy_port proxy_proto < /run/proxy-address
host_ports=$(cat /run/host-ports)
relay_port=$(python3 -c 'import sys; sys.path.insert(0, "/usr/local/bin"); import portfwd; print(portfwd.RELAY_PORT)')
router=$(ip -4 route show default dev eth0 | awk 'NR==1 {print $3}')
test -n "$router"
# Outbound access to the docker-bridge host address: only ports the profile lists (default: none).
host_rule=''
[[ -z "$host_ports" ]] || host_rule="add rule inet ai_guard output ip daddr $router tcp dport { $host_ports } accept"
docker_subnet=$(ip -o -4 addr show dev eth0 | awk 'NR==1 {print $4}' | python3 -c 'import ipaddress,sys; print(ipaddress.ip_interface(sys.stdin.read().strip()).network)')
# A single nft transaction replaces rules without an unprotected interval.
nft list table inet ai_guard >/dev/null 2>&1 || nft add table inet ai_guard
nft -f - <<RULES
flush table inet ai_guard
add set inet ai_guard country_allowed { type inet_proto; flags timeout; }
flush set inet ai_guard country_allowed
add chain inet ai_guard early_output { type filter hook output priority -310; policy accept; }
add rule inet ai_guard early_output ip daddr 127.0.0.11 drop
add chain inet ai_guard local_route { type route hook output priority -150; policy accept; }
add rule inet ai_guard local_route ct mark 1 ct direction reply meta mark set 1
add chain inet ai_guard output { type filter hook output priority -140; policy drop; }
add chain inet ai_guard input { type filter hook input priority -140; policy drop; }
add chain inet ai_guard forward { type filter hook forward priority -310; policy drop; }
add rule inet ai_guard output meta nfproto ipv6 counter drop
add rule inet ai_guard output ct mark 1 ct direction reply accept
$host_rule
# Loopback of the namespace is not an exit: servers, the resolver and the port relay talk over it.
add rule inet ai_guard output oifname "lo" ip saddr 127.0.0.1 ip daddr 127.0.0.1 accept
add rule inet ai_guard output meta skuid 65532 oifname "eth0" ip daddr $proxy_ip $proxy_proto dport $proxy_port counter accept
add rule inet ai_guard output ip daddr $proxy_ip counter drop
add rule inet ai_guard output ip daddr $docker_subnet counter drop
add rule inet ai_guard output ip daddr { 0.0.0.0/8, 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.0.0.0/24, 192.168.0.0/16, 198.18.0.0/15, 224.0.0.0/4, 240.0.0.0/4 } counter drop
add rule inet ai_guard output tcp dport 53 counter drop
# The country probe must traverse the same chain before the lease opens.
add rule inet ai_guard output meta skuid 65532 oifname "tun0" tcp dport 443 accept
add rule inet ai_guard output oifname "tun0" meta l4proto @country_allowed counter accept
add rule inet ai_guard output oifname "tun0" meta l4proto tcp reject with tcp reset
add rule inet ai_guard output counter drop
add rule inet ai_guard input meta nfproto ipv6 counter drop
# The port relay answers only the docker-bridge host address; replies are marked so they skip the TUN.
add rule inet ai_guard input iifname "eth0" ip saddr $router tcp dport $relay_port ct mark set 1 accept
add rule inet ai_guard input iifname "eth0" ip saddr $router ct state established accept
add rule inet ai_guard input iifname "lo" ip saddr 127.0.0.1 accept
add rule inet ai_guard input iifname "eth0" ip saddr $proxy_ip $proxy_proto sport $proxy_port accept
add rule inet ai_guard input iifname "tun0" tcp sport 443 ct state established accept
add rule inet ai_guard input iifname "tun0" meta l4proto @country_allowed accept
add rule inet ai_guard input iifname "tun0" meta l4proto tcp reject with tcp reset
add rule inet ai_guard input counter drop
RULES
# Keep the original route across process restarts; only the proxy uses eth0.
ip route replace table 100 default via "$router" dev eth0
ip rule show | grep -q "fwmark 0x1 lookup 100" || ip rule add fwmark 1 lookup 100 priority 100
# Docker peers already have a direct route. A /32 via the host would require forwarding.
if [[ -z $(ip -4 route show match "$proxy_ip" dev eth0 scope link) ]]; then
    ip route replace "$proxy_ip/32" via "$router" dev eth0
fi
if [[ ! -c /dev/net/tun ]]; then
    install -d -m 0755 /dev/net
    mknod -m 0666 /dev/net/tun c 10 200
fi
ip link show tun0 >/dev/null 2>&1 || ip tuntap add dev tun0 mode tun user 65532
ip address replace 198.18.0.1/15 dev tun0
ip link set tun0 up
ip route replace default dev tun0 metric 1
# Raise Docker's default route metric, keeping it solely for restart discovery.
ip route del default via "$router" dev eth0 2>/dev/null || true
ip route replace default via "$router" dev eth0 metric 100
cleanup() {
    trap - EXIT TERM INT
    kill "${mihomo_pid:-}" "${doh_pid:-}" "${dns_pid:-}" "${country_pid:-}" "${relay_pid:-}" 2>/dev/null || true
    wait 2>/dev/null || true
    # Never remove the firewall or routes on exit.
}
trap cleanup EXIT
trap 'exit 143' TERM INT
mihomo_log=/dev/null
if [[ ${AI_BOX_CHECK:-} == 1 ]]; then
    mihomo_log=/run/mihomo-check.log
fi
python3 /usr/local/bin/mihomo-run.py >"$mihomo_log" 2>&1 &
mihomo_pid=$!
setpriv --reuid=65534 --regid=65534 --clear-groups --bounding-set=-all \
    python3 /usr/local/bin/doh-proxy.py &
doh_pid=$!
unbound -d -c /etc/unbound/gateway.conf &
dns_pid=$!
printf '%s\n' "$mihomo_pid" > /run/mihomo.pid
printf '%s\n' "$doh_pid" > /run/doh.pid
printf '%s\n' "$dns_pid" > /run/dns.pid
if [[ ${AI_BOX_CHECK:-} == 1 ]]; then
    python3 /usr/local/bin/gateway-config.py --check
    if [[ ${AI_BOX_DETECT_TZ:-} == 1 ]]; then
        python3 /usr/local/bin/country-guard.py --detect-tz
        exit 0
    fi
    nft 'add element inet ai_guard country_allowed { tcp timeout 30s }'
    if ! dig +time=8 +tries=1 +short @127.0.0.1 api.anthropic.com A | grep -Eq '^[0-9]+(\.[0-9]+){3}$'; then
        echo 'DNS: failed'
        exit 1
    fi
    echo 'DNS: ok'
    nft 'flush set inet ai_guard country_allowed'
    python3 /usr/local/bin/country-guard.py --check-tz
    exit 0
fi
python3 /usr/local/bin/country-guard.py &
country_pid=$!
setpriv --reuid=65534 --regid=65534 --clear-groups --bounding-set=-all \
    python3 /usr/local/bin/portfwd.py relay &
relay_pid=$!
printf '%s\n' "$relay_pid" > /run/relay.pid
wait -n "$mihomo_pid" "$doh_pid" "$dns_pid" "$country_pid" "$relay_pid" || true
exit 1
