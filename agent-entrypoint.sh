#!/bin/bash
set -euo pipefail
# Docker client proxy defaults must not reach the agent or its child processes.
for name in $(compgen -e); do
    case "${name,,}" in *_proxy|anthropic_base_url) unset "$name" ;; esac
done
# shellcheck source=ensure-locale.sh
source "$(dirname "$0")/ensure-locale.sh"
ensure_locale "${HOME:-/tmp}/.cache/ai-box/locale"
if [[ -d /run/session-import ]]; then
    python3 /usr/local/lib/ai-box/session-import.py --install /run/session-import
fi
exec "$@"
