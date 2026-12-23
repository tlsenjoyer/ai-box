#!/bin/sh
# pgrep and pkill for agents. An agent's command usually runs in a shell whose own command line contains the
# pattern, so `pgrep -f NAME` finds that shell and `pkill -f NAME` kills it. Ignore the calling processes.
exec "/usr/bin/${0##*/}" --ignore-ancestors "$@"
