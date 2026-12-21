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
if [[ -d /run/ai-box-host/orca-paste ]]; then
    python3 /usr/local/lib/ai-box/host-bridge.py --sync-paste-once || true
    python3 /usr/local/lib/ai-box/host-bridge.py --sync-paste 2>/dev/null &
fi
# Host MCP servers that speak HTTP expect 127.0.0.1:PORT, so serve each one there through host-mcp.
# Sessions of one profile share this port; a session that finds it taken retries until it frees up.
for entry in ${HOST_MCP_PORTS:-}; do
    (while :; do
        socat "TCP-LISTEN:${entry#*=},bind=127.0.0.1,reuseaddr,fork" "EXEC:host-mcp ${entry%%=*}" 2>/dev/null
        sleep 2
    done) &
done
exec "$@"
