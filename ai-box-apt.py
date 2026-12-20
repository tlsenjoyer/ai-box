#!/usr/bin/env python3
"""Install Debian packages into the running agent container and record them for the next image build.

The container has no sudo and runs with no-new-privileges, so the install goes through the Docker socket the
agent already has: `docker exec --privileged -u root` into its own container. The Docker socket is already
root-equivalent on the host, so this opens nothing new. A package is recorded only after apt installed it,
so a typo cannot break the next image build.
"""
import os
from pathlib import Path
import re
import subprocess
import sys

LIST = Path(os.environ.get('AI_BOX_APT_LIST', '/etc/ai-box/packages/apt.txt'))
# Debian package name; an optional architecture qualifier like :i386 is not supported.
NAME = re.compile(r'^[a-z0-9][a-z0-9+.-]+$')
USAGE = 'usage: ai-box-apt install PACKAGE...\n       ai-box-apt list'
SUDO_HINT = ('sudo: not available in ai-box (the container runs without privileges).\n'
             'Install Debian packages with: ai-box-apt install PACKAGE...')


def container_id(mountinfo='/proc/self/mountinfo'):
    match = re.search(r'/containers/([0-9a-f]{64})/', Path(mountinfo).read_text())
    if not match:
        sys.exit('ai-box-apt: cannot find this container id in /proc/self/mountinfo')
    return match.group(1)


def recorded():
    try:
        lines = LIST.read_text().splitlines()
    except FileNotFoundError:
        return []
    return [word for line in lines for word in line.split('#', 1)[0].split()]


def install(names):
    if not names:
        sys.exit(USAGE)
    bad = [name for name in names if not NAME.match(name)]
    if bad:
        sys.exit(f'ai-box-apt: not a Debian package name: {", ".join(bad)}')
    script = 'apt-get update -qq && apt-get install -y --no-install-recommends "$@"'
    code = subprocess.run(['docker', 'exec', '--privileged', '-u', 'root', '-e', 'DEBIAN_FRONTEND=noninteractive',
                           container_id(), 'sh', '-c', script, 'sh', *names]).returncode
    if code:
        print('ai-box-apt: apt-get failed; nothing recorded', file=sys.stderr)
        return code
    known = set(recorded())
    new = [name for name in dict.fromkeys(names) if name not in known]
    if not new:
        return 0
    try:
        with LIST.open('a') as stream:
            stream.write(''.join(f'{name}\n' for name in new))
    except OSError as error:
        print(f'ai-box-apt: installed for this session only; cannot record in {LIST}: {error}', file=sys.stderr)
        return 0
    print(f'ai-box-apt: recorded {", ".join(new)} in the image package list; the next ai-box start rebuilds the image',
          file=sys.stderr)
    return 0


def sudo(args):
    """Route `sudo apt-get install` / `sudo apt install` to install(); refuse anything else."""
    while args and args[0].startswith('-'):
        args = args[1:]
    if len(args) >= 2 and args[0] in ('apt-get', 'apt') and args[1] == 'install':
        return install([arg for arg in args[2:] if not arg.startswith('-')])
    print(SUDO_HINT, file=sys.stderr)
    return 1


def main(argv):
    if Path(argv[0]).name == 'sudo':
        return sudo(argv[1:])
    if argv[1:2] == ['install']:
        return install(argv[2:])
    if argv[1:] == ['list']:
        print('\n'.join(recorded()))
        return 0
    sys.exit(USAGE)


if __name__ == '__main__':
    sys.exit(main(sys.argv))
