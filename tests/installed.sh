#!/bin/bash
# Run explicitly in the working image, without network or host credentials.
set -euo pipefail
test "$(id -u)" -ne 0
for command in rg fd tree ast-grep ctags jq yq htmlq pup pandoc sqlite3 curl http wget lynx w3m nc socat dig git gh gcc g++ make pip3 uv node npm bwrap tmux expect shellcheck pdftotext tesseract ffmpeg convert ansible vim nvim ssh scp sftp rsync openssl ip ps killall file less unzip zip xz zstd python3 pkg-config pnpm gitleaks java javac yt-dlp psql go gofmt docker orca ping rtk; do
    command -v "$command" >/dev/null || { echo "FAIL: missing $command"; exit 1; }
done
docker compose version
version=$(claude --version)
[[ "$version" == *2.1.337* ]]
test -f /opt/claude/.clawgod/cli.cjs
test -x /opt/claude/.local/bin/claude.orig
test "$(locale charmap)" = UTF-8
scratch=$(mktemp -d)
trap 'rm -rf -- "$scratch"' EXIT
cat > "$scratch/Check.java" <<'JAVA'
public class Check {
    public static void main(String[] args) { System.out.println("java-ok"); }
}
JAVA
javac -d "$scratch" "$scratch/Check.java"
test "$(java -cp "$scratch" Check)" = java-ok
cat > "$scratch/main.go" <<'GO'
package main
import "fmt"
func main(){fmt.Println("go-ok")}
GO
gofmt -w "$scratch/main.go"
test "$(go run "$scratch/main.go")" = go-ok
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
printf 'PASS: required commands, standard ClawGod/native Claude, pinned Antigravity CLI and RTK outside home, UTF-8, nonroot Java/Go\n'
