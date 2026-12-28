#!/bin/sh
# Keep actual curl for the HTTP traffic tests.
case "$*" in
    *--write-out*) printf 200 >&2 ;;
esac
case "$*" in
    *cdn-cgi/trace*) printf 'ip=192.0.2.1\nloc=NL\n' ;;
    *dns-query*) echo '{"Answer":[{"type":1,"data":"192.0.2.10"}]}' ;;
    *ipinfo.io/json*) echo '{"ip":"192.0.2.1","timezone":"Europe/Amsterdam","country":"NL"}' ;;
    *) exec /usr/bin/curl "$@" ;;
esac
