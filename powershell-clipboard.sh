#!/bin/sh
# Installed as /usr/local/bin/powershell.exe in the agent image.
# Claude Code sees "microsoft" in the WSL2 kernel name, treats the container as WSL and copies a
# selection by running powershell.exe with a fixed Set-Clipboard/Get-Clipboard script, and reads a pasted
# image with a fixed Clipboard::GetImage() script. This maps only those three calls: first to the host's Windows PowerShell through the host bridge (so copies land in
# Win+V history), then to xclip on the forwarded X11/WSLg display. Anything else fails as if PowerShell
# were absent.
bridge=${AI_BOX_CLIPBOARD_BRIDGE:-/usr/local/lib/ai-box/clipboard}
command=
for arg; do command=$arg; done
case $command in
    *Set-Clipboard*)
        text=$(mktemp) || exit 1
        trap 'rm -f "$text"' EXIT
        cat > "$text"
        "$bridge" set < "$text" > /dev/null 2>&1 && exit 0
        xclip -selection clipboard -i < "$text" > /dev/null 2>&1
        ;;
    *'Get-Clipboard -Raw'*)
        output=$("$bridge" get 2> /dev/null; status=$?; printf x; exit $status) && { printf %s "${output%x}"; exit 0; }
        exec xclip -selection clipboard -o
        ;;
    *'[System.Windows.Forms.Clipboard]::GetImage()'*)
        # Claude Code decodes base64 PNG from stdout. WSLg syncs only text to X11, so the bridge comes first.
        image=$("$bridge" image 2> /dev/null) && [ -n "$image" ] && { printf '%s\n' "$image"; exit 0; }
        image=$(xclip -selection clipboard -o -t image/png 2> /dev/null | base64 -w 0) && [ -n "$image" ] || exit 1
        printf '%s\n' "$image"
        ;;
    *)
        echo 'powershell.exe: not available in ai-box (only Claude Code clipboard calls are mapped)' >&2
        exit 127
        ;;
esac
