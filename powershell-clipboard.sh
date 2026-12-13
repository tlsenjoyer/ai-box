#!/bin/sh
# Installed as /usr/local/bin/powershell.exe in the agent image.
# Claude Code sees "microsoft" in the WSL2 kernel name, treats the container as WSL and copies a
# selection by running powershell.exe with a fixed Set-Clipboard/Get-Clipboard script. This maps only
# those two calls to xclip on the forwarded X11/WSLg display; anything else fails as if PowerShell were absent.
command=
for arg; do command=$arg; done
case $command in
    *Set-Clipboard*) exec xclip -selection clipboard -i ;;
    *'Get-Clipboard -Raw'*) exec xclip -selection clipboard -o ;;
esac
echo 'powershell.exe: not available in ai-box (only Claude Code clipboard calls are mapped to xclip)' >&2
exit 127
