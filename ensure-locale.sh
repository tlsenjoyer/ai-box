#!/bin/bash
# Generate non-default glibc locales on demand into a user-writable LOCPATH.

ensure_locale() {
    local cache_dir="$1"
    local target="${LC_ALL:-${LANG:-}}"
    case "$target" in
        ''|C|POSIX|C.UTF-8|C.utf8|en_US.UTF-8|en_US.utf8) return 0 ;;
    esac
    if [[ ! "$target" =~ ^[A-Za-z][A-Za-z0-9_@.-]*$ || "$target" == *..* ]]; then
        echo "ai-box: invalid locale: $target" >&2
        return 1
    fi
    local dir="$cache_dir"
    if ! (umask 022 && mkdir -p "$dir" 2>/dev/null) || [[ ! -w "$dir" ]]; then
        dir=/tmp/locale
        (umask 022 && mkdir -p "$dir")
    fi
    if [[ -f "$dir/$target/LC_CTYPE" ]]; then
        export LOCPATH="$dir${LOCPATH:+:$LOCPATH}"
        return 0
    fi
    if python3 -c 'import locale, sys; locale.setlocale(locale.LC_ALL, sys.argv[1])' "$target" 2>/dev/null; then
        return 0
    fi
    local base="${target%%@*}"
    local modifier=""
    if [[ "$target" == *@* ]]; then
        modifier="@${target#*@}"
    fi
    local input="${base%%.*}"
    local charmap="UTF-8"
    if [[ "$base" == *.* ]]; then
        charmap="${base#*.}"
    fi
    local tmp_loc="$dir/.${target}.$$"
    rm -rf -- "$tmp_loc"
    if ! (umask 022 && localedef -i "${input}${modifier}" -f "$charmap" "$tmp_loc"); then
        rm -rf -- "$tmp_loc"
        return 1
    fi
    if [[ ! -f "$dir/$target/LC_CTYPE" ]]; then
        rm -rf -- "${dir:?}/${target:?}"
        mv -T "$tmp_loc" "$dir/$target" 2>/dev/null || rm -rf -- "$tmp_loc"
    else
        rm -rf -- "$tmp_loc"
    fi
    export LOCPATH="$dir${LOCPATH:+:$LOCPATH}"
}
