#!/bin/bash
# Runs inside the gateway image: the real resolver refuses blocked domains and their subdomains.
set -euo pipefail
export SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test EXPECTED_EXIT_COUNTRY=
export BLOCKED_DOMAINS='play.googleapis.com, Sentry.IO, datadoghq.com, browser-intake-us5-datadoghq.com, statsig.anthropic.com'
python3 /usr/local/bin/gateway-config.py
unbound-checkconf /etc/unbound/gateway.conf
unbound -d -c /etc/unbound/gateway.conf >/dev/null 2>&1 &
resolver=$!
trap 'kill "$resolver" 2>/dev/null || true' EXIT
for ((attempt=0; attempt<50; attempt++)); do
    dig +time=1 +tries=1 @127.0.0.1 localhost A >/dev/null 2>&1 && break
    sleep 0.1
done
status() { dig +time=2 +tries=1 @127.0.0.1 "$1" A | sed -n 's/.*status: \([A-Z]*\).*/\1/p'; }
for name in play.googleapis.com a.b.play.googleapis.com sentry.io o1.ingest.sentry.io \
        http-intake.logs.us5.datadoghq.com browser-intake-us5-datadoghq.com statsig.anthropic.com; do
    test "$(status "$name")" = REFUSED || { echo "FAIL: $name was not refused"; exit 1; }
done
# Positive control: the resolver answers other names differently (it has no upstream offline, so not REFUSED).
test "$(status example.com)" != REFUSED || { echo 'FAIL: unrelated name refused'; exit 1; }
test "$(status api.anthropic.com)" != REFUSED || { echo 'FAIL: api.anthropic.com refused'; exit 1; }
test "$(status notsentry.io)" != REFUSED || { echo 'FAIL: sibling domain refused'; exit 1; }
# An empty list refuses nothing.
kill "$resolver"; wait "$resolver" 2>/dev/null || true
BLOCKED_DOMAINS='' python3 /usr/local/bin/gateway-config.py
test ! -s /run/blocked-domains.conf
echo 'PASS: blocked domains and subdomains get REFUSED; other names, including a sibling domain, are not refused; empty list blocks nothing'
