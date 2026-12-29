# Проверки

```bash
python3 tests/check.py
python3 tests/integrations.py
python3 tests/launcher.py
python3 tests/proxies.py
python3 tests/diagnostics.py  # нужен Docker
python3 tests/mihomo.py       # нужен собранный образ ai-box-vpn-gateway
python3 tests/refresh.py      # нужен собранный образ ai-box-vpn-gateway
python3 tests/ports.py      # нужен Docker
bash -n entrypoint.sh agent-entrypoint.sh tests/*.sh
```

Сетевые проверки шлюза (`tests/firewall.sh`, `tests/country.sh`, `tests/blocked.sh`, `tests/slow-dns.sh`, `tests/tun.sh`) запускаются внутри образа шлюза; `tests/tun.sh`:

```bash
docker run --rm --read-only --cap-drop ALL --cap-add NET_ADMIN --cap-add MKNOD \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add CHOWN \
  --cap-add NET_BIND_SERVICE --cap-add KILL --device-cgroup-rule 'c 10:200 rwm' \
  --security-opt no-new-privileges --tmpfs /run --tmpfs /tmp \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --sysctl net.ipv4.ip_unprivileged_port_start=1024 \
  --entrypoint bash -v "$PWD/tests/tun.sh:/test:ro" ai-box-vpn-gateway /test
```

Что проверено вживую, а что ещё нет, — в [CHECKS.md](../CHECKS.md).
