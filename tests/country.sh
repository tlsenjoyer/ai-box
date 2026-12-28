#!/bin/bash
# Offline state-machine test in a disposable gateway namespace, no real proxy.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test
sed '/# Keep the original route/,$d' /usr/local/bin/entrypoint.sh > /tmp/install-firewall
bash /tmp/install-firewall
mkdir -m 755 /tmp/mockbin
cat > /tmp/mockbin/curl <<'CURL'
#!/bin/sh
test "$(id -u)" = 65532 || exit 1
printf 200 >&2
case "$*" in
    *cdn-cgi/trace*) cat /tmp/trace ;;
    *dns-query*) echo '{"Answer":[{"type":1,"data":"192.0.2.10"}]}' ;;
    *) echo geo >> /tmp/requests; cat /tmp/geo ;;
esac
CURL
chmod 755 /tmp/mockbin/curl
touch /tmp/requests
chown 65532 /tmp/requests
exit_at() {
    printf '{"ip":"203.0.113.%s","country":"US","timezone":"%s"}' "$1" "$2" > /tmp/geo
    printf 'ip=203.0.113.%s\nloc=%s\n' "$1" "${3:-US}" > /tmp/trace
    chmod 644 /tmp/trace /tmp/geo
}
assert_lease() {
    nft -j list set inet ai_guard country_allowed | python3 -c '
import json,sys
sets=[entry["set"] for entry in json.load(sys.stdin)["nftables"] if "set" in entry]
assert bool(sets[0].get("elem")) == bool(int(sys.argv[1])), "unexpected country lease"
' "$1"
}
export EXPECTED_TZ=America/New_York PATH=/tmp/mockbin:$PATH PYTHONPATH=/usr/local/bin
sed 's/^INTERVAL = 30/INTERVAL = 2/;s/^LIFETIME = 90/LIFETIME = 6/' /usr/local/bin/country-guard.py > /tmp/guard.py
exit_at 8 America/Detroit
EXPECTED_EXIT_COUNTRY=US EXPECTED_TZ=America/Los_Angeles python3 /tmp/guard.py --check
test ! -s /tmp/requests
test "$(python3 /tmp/guard.py --detect-tz)" = $'Detected-Timezone: America/Detroit\nDetected-Country: US'
setpriv --reuid=65532 --regid=65532 --clear-groups truncate -s 0 /tmp/requests
exit_at 9 America/Detroit
EXPECTED_EXIT_COUNTRY=US python3 /tmp/guard.py &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
sleep 4
assert_lease 1
test "$(wc -l < /tmp/requests)" = 1
exit_at 10 America/Detroit NL
sleep 3
assert_lease 0
kill "$pid"
timeout 5 tail --pid="$pid" -f /dev/null
wait "$pid" || true
exit_at 11 America/Detroit
EXPECTED_EXIT_COUNTRY='' python3 /tmp/guard.py &
pid=$!
sleep 2
assert_lease 1
exit_at 12 America/Los_Angeles
sleep 3
assert_lease 0
exit_at 13 America/New_York
sleep 3
assert_lease 1
exit_at 14 invalid NL
sleep 3
assert_lease 0
exit_at 15 America/New_York
sleep 3
assert_lease 1
exit_at 16 invalid
sleep 7
kill -0 "$pid"
assert_lease 0
# The lease must expire in the kernel even if the checker dies.
kill "$pid"
timeout 5 tail --pid="$pid" -f /dev/null
wait "$pid" || true
nft -f - <<'NFT'
flush set inet ai_guard country_allowed
add element inet ai_guard country_allowed { tcp timeout 1s }
NFT
sleep 2
assert_lease 0
echo 'PASS: cached GeoIP, country and timezone drift, recovery, lookup failure and kernel expiry'
