#!/usr/bin/env python3
"""Open the gateway-owned TUN interface, then hand its fd to unprivileged Mihomo."""
import fcntl
import os
import struct
import sys

TUNSETIFF = 0x400454CA
IFF_TUN_NO_PI = 0x1001

fd = os.open('/dev/net/tun', os.O_RDWR | os.O_CLOEXEC)
fcntl.ioctl(fd, TUNSETIFF, struct.pack('16sH22x', b'tun0', IFF_TUN_NO_PI))
if fd != 3:
    os.dup2(fd, 3)
else:
    os.set_inheritable(fd, True)
os.setgroups([])
os.setgid(65532)
os.setuid(65532)
os.execv('/usr/local/bin/mihomo', ['mihomo', '-d', '/tmp', '-f', '/run/mihomo.yaml'])
