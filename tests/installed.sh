#!/bin/bash
# Run explicitly in the working image, without network or host credentials.
set -euo pipefail
test "$(id -u)" -ne 0
test "$(id -un)" = agent
test "$HOME" = /home/agent
test ! -e /home/claude && test ! -L /home/claude
for command in rg fd tree ast-grep ctags jq yq htmlq pup pandoc sqlite3 curl http wget lynx w3m nc socat dig git gh gcc g++ make pip3 uv node npm bwrap tmux expect shellcheck pdftotext ffmpeg convert ansible vim nvim ssh scp sftp rsync openssl ip ps killall file less unzip zip xz zstd python3 pkg-config pnpm playwright-cli gitleaks yt-dlp psql go gofmt docker orca ping rtk mise xclip powershell.exe ai-box-apt; do
    command -v "$command" >/dev/null || { echo "FAIL: missing $command"; exit 1; }
done
# Shared libraries Playwright's Chromium needs; the agent cannot apt-get them without root.
for lib in libatk-1.0.so.0 libatk-bridge-2.0.so.0 libatspi.so.0 libXcomposite.so.1 libXdamage.so.1 libgbm.so.1 libnss3.so libasound.so.2 libxkbcommon.so.0; do
    ldconfig -p | grep -Fq "$lib" || { echo "FAIL: missing Chromium library $lib"; exit 1; }
done
# pgrep and pkill ignore the shell that calls them, even when its command line contains the pattern.
timeout 10 bash -c 'while pgrep -f no-such-program-7f3a >/dev/null; do sleep 0.1; done' \
    || { echo "FAIL: pgrep -f matches its own shell"; exit 1; }
# sudo is the ai-box-apt shim: it refuses anything but apt installs and points to ai-box-apt.
test "$(readlink -f "$(command -v sudo)")" = /usr/local/lib/ai-box/ai-box-apt.py
if sudo true 2>/dev/null; then echo "FAIL: sudo must refuse non-apt commands"; exit 1; fi
for removed in tesseract java javac; do
    if command -v "$removed" >/dev/null 2>&1; then
        echo "FAIL: unexpected removed command $removed"
        exit 1
    fi
done
if dpkg-query -W -f='${Status}\n' locales-all 2>/dev/null | grep -q 'install ok installed'; then
    echo "FAIL: locales-all must not be installed"
    exit 1
fi
docker compose version
version=$(claude --version)
[[ "$version" == *2.1.357* ]]
test -f /opt/claude/.clawgod/cli.cjs
test -x /opt/claude/.local/bin/claude.orig
test "$(locale charmap)" = UTF-8
test -f /etc/localtime && test ! -L /etc/localtime
test "$(TZ=UTC date +%Z)" = UTC
test "$(TZ=Etc/UTC date +%Z)" = UTC
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
# Custom non-default BOX_LOCALE is generated on demand via LOCPATH as non-root.
mkdir -p "$scratch/loc_home"
loc_out=$(HOME="$scratch/loc_home" LANG=nl_NL.UTF-8 LC_ALL=nl_NL.UTF-8 /usr/local/bin/agent-entrypoint python3 -c \
    'import locale, os; locale.setlocale(locale.LC_ALL, ""); print(os.environ.get("LOCPATH", ""), locale.getlocale())')
[[ "$loc_out" == *"/.cache/ai-box/locale"* && "$loc_out" == *"nl_NL"* ]]
cat > "$scratch/main.go" <<'GO'
package main
import "fmt"
func main(){fmt.Println("go-ok")}
GO
gofmt -w "$scratch/main.go"
test "$(go run "$scratch/main.go")" = go-ok
# Verify tool binaries run cleanly.
ffmpeg -version >/dev/null
mise --version >/dev/null
yq --version >/dev/null
htmlq --version >/dev/null
gitleaks version >/dev/null
pup --version >/dev/null
playwright-cli --version >/dev/null
test "$PLAYWRIGHT_MCP_BROWSER" = chromium
# Pre-created .cache/ms-playwright prevents Docker from creating .cache as root:root on fresh volumes.
test -d /home/agent/.cache && test -w /home/agent/.cache
test -d /home/agent/.cache/ms-playwright && test -w /home/agent/.cache/ms-playwright
test "$(uv run --no-project --offline python3 -c 'print("uv-ok")')" = uv-ok
# Antigravity CLI: pinned release outside the home volume, no self-update, file token storage.
agy_path=$(command -v agy)
[[ "$(readlink -f "$agy_path")" == /opt/agy/* ]]
[[ "$(agy --version)" == "${EXPECTED_AGY_VERSION:-1.5.28}" ]]
test "$AGY_CLI_DISABLE_AUTO_UPDATE" = true
test "$AGY_CLI_FORCE_FILE_TOKEN_STORAGE" = 1
test -z "$(find /opt/agy -writable -type f 2>/dev/null)"
# RTK: pinned release outside the home volume, telemetry disabled.
[[ "$(readlink -f "$(command -v rtk)")" == /usr/local/bin/rtk ]]
[[ "$(rtk --version)" == "rtk ${EXPECTED_RTK_VERSION:-1.3.0}" ]]
test "$RTK_TELEMETRY_DISABLED" = 1
test "$ORCA_CLI_COMMAND" = orca
printf 'PASS: agent user/home, required commands, removed packages absent, ClawGod/native Claude, pinned Antigravity CLI and RTK outside home, ORCA_CLI_COMMAND, UTF-8, nonroot Go\n'
