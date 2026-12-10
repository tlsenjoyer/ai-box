#!/bin/bash
# Offline state-machine test in a disposable gateway namespace, no real proxy.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test DEV_PORTS=3000,5173,8000
sed '/# Keep the original route/,$d' /usr/local/bin/entrypoint.sh > /tmp/install-firewall
bash /tmp/install-firewall
mkdir -m 755 /tmp/mockbin
cat > /tmp/mockbin/curl <<'CURL'
#!/bin/sh
cat /tmp/country-response
CURL
chmod 755 /tmp/mockbin/curl
printf 'ip=203.0.113.9\nloc=NL\n' > /tmp/country-response
chmod 644 /tmp/country-response
assert_lease() {
    nft -j list set inet ai_guard country_allowed | python3 -c '
import json,sys
sets=[entry["set"] for entry in json.load(sys.stdin)["nftables"] if "set" in entry]
assert bool(sets[0].get("elem")) == bool(int(sys.argv[1])), "unexpected country lease"
' "$1"
}
export EXPECTED_EXIT_COUNTRY=NL PATH=/tmp/mockbin:$PATH
python3 /usr/local/bin/country-guard.py &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
sleep 2
assert_lease 1
printf 'ip=203.0.113.10\nloc=US\n' > /tmp/country-response
sleep 31
assert_lease 0
printf 'ip=203.0.113.11\nloc=NL\n' > /tmp/country-response
sleep 31
assert_lease 1
printf 'ip=203.0.113.11\nloc=ZZ\n' > /tmp/country-response
sleep 92
kill -0 "$pid"
assert_lease 0
# The lease must expire in the kernel even if the checker dies.
kill "$pid"
wait "$pid" || true
nft -f - <<'NFT'
flush set inet ai_guard country_allowed
add element inet ai_guard country_allowed { tcp timeout 1s }
NFT
sleep 2
assert_lease 0
echo 'PASS: country match, mismatch, in-country IP rotation/recovery; kernel lease expires without checker'
