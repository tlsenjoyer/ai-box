#!/bin/bash
set -euo pipefail
# Docker client proxy defaults must not reach the agent or its child processes.
for name in $(compgen -e); do
    case "${name,,}" in *_proxy|anthropic_base_url) unset "$name" ;; esac
done
# shellcheck source=ensure-locale.sh
source "$(dirname "$0")/ensure-locale.sh"
ensure_locale "${HOME:-/tmp}/.cache/ai-box/locale"
# ai-box passes the host TERM; keep it only when this image can describe that terminal.
if [[ -n "${TERM:-}" ]] && ! infocmp "$TERM" >/dev/null 2>&1; then
    export TERM=xterm-256color
fi
if [[ -d /run/session-import ]]; then
    python3 /usr/local/lib/ai-box/session-import.py --install /run/session-import
fi
# Background helpers get no stdout: otherwise a caller reading this script's output waits for them forever.
if [[ -d /run/ai-box-host/orca-paste ]]; then
    python3 /usr/local/lib/ai-box/host-bridge.py --sync-paste-once || true
    python3 /usr/local/lib/ai-box/host-bridge.py --sync-paste >/dev/null 2>&1 &
fi
# Ports published by the host's Docker containers answer on localhost here too, as they do on the host.
if [[ -S /run/ai-box-host/control.sock ]]; then
    python3 /usr/local/lib/ai-box/host-bridge.py --docker-ports >/dev/null 2>&1 &
fi
# Host MCP servers that speak HTTP expect 127.0.0.1:PORT, so serve each one there through host-mcp.
# Sessions of one profile share this port; a session that finds it taken retries until it frees up.
for entry in ${HOST_MCP_PORTS:-}; do
    (while :; do
        socat "TCP-LISTEN:${entry#*=},bind=127.0.0.1,reuseaddr,fork" "EXEC:host-mcp ${entry%%=*}"
        sleep 2
    done) >/dev/null 2>&1 &
done
exec "$@"
