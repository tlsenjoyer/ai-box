#!/bin/bash
set -euo pipefail
# Docker client proxy defaults must not reach Claude or its child processes.
for name in $(compgen -e); do
    case "${name,,}" in *_proxy|anthropic_base_url) unset "$name" ;; esac
done
if [[ -d /run/session-import ]]; then
    python3 /usr/local/lib/claude-box/session-import.py --install /run/session-import
fi
exec "$@"
