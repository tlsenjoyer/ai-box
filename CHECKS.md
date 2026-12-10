# Приёмка обновлённой #1 — 2026-12-09

Среда: WSL2, Docker Engine 29.10.1; на хосте `/dev/net/tun` отсутствует, gateway создаёт узел только внутри контейнера. Реальные SOCKS5-реквизиты и пользовательский OAuth не использовались. Внешняя приёмка пока не завершена.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Python и shell syntax | PASS | `py_compile`, `bash -n`, ShellCheck `-S warning` по launcher, entrypoints и shell tests |
| Контракты конфигурации/launcher/environment | PASS | `tests/check.py`: URI, шлюз не разрешает имя, country validation, argv/exit, очистка environment |
| Локальный транспорт хостовых команд | PASS | Фикстура Unix-сокета: stdin/stdout/stderr, exit 37; это не сетевая приёмка SSH |
| Импорт сессий | PASS | Фикстуры prepare/install, subagents, повторный запуск сохраняет продолжение и оригинал, оборванный JSONL отклоняется |
| Закрытая политика firewall | PASS | В отдельном gateway namespace без TUN: прямые TCP/UDP/Docker DNS заблокированы; вырос drop counter, capture на eth0 = 0, drops = 0; повторная установка правил проходит |
| Country state machine | PASS | Фиктивные ответы curl: совпадение, несовпадение, смена IP/восстановление; реальный nft lease истекает без проверяющего процесса |
| Сборка gateway | PASS | Обновлённый образ собран локально |
| Запуск шлюза с TUN | PASS | `tests/tun.sh` запущен с Compose-equivalent capabilities/device rule: in-container TUN создан, unprivileged tun2socks и DNS живы, маршрут через `tun0`, IPv6 выключен |
| Сборка рабочего образа / ClawGod / mise Java / весь CLI | PASS | `tests/installed.sh`: установлен стандартный ClawGod/native Claude, Java и Go запускаются без сети от непривилегированного UID; обязательные CLI и Docker Compose доступны |
| Windows Orca CLI с хоста WSL | PASS | Найден работающий exe; `status --json` сообщил доступный desktop runtime 1.4.298. Пользователь сообщил версию приложения 1.4.301; обновление не выполнялось |
| Браузер Orca из контейнера | PASS | Контейнер создал страницу в существующей Orca и выполнил JavaScript; `/tmp/claude-box-orca-browser-test.log`. Внешняя Orca не обновлялась |
| Изоляция Orca от постороннего контейнера | NOT RUN | Отказ отдельного контейнера без mount ещё не подтверждён |
| Реальные SSH 22/40000/50000/произвольный, scp/sftp/Ansible/sshnode/Git SSH | NOT RUN | Нужен контролируемый SSH-получатель; работающий SOCKS5 для одновременного сравнения маршрутов |
| ICMPv4 Echo на получателе и при отказе SOCKS5 | NOT RUN | Нужны контролируемый получатель и работающий сетевой запуск; синтетический ответ не используется |
| Разрешение имени SOCKS5 на хосте (детерминированный выбор, игнор внешнего адреса, ошибка при устаревшей настройке) | PASS | `tests/check.py` через публичный запуск launcher с поддельными `docker`/`curl`: наименьший адрес, текущий адрес сохраняется, внешний `SOCKS5_RESOLVED_IP` игнорируется, `SOCKS5_BOOTSTRAP_IP`/`SOCKS5_RESOLVED_IP` в env-файле дают ошибку с подсказкой, неразрешённое имя останавливает запуск до `up`/`run`. В этих тестах Cloudflare подменён поддельным `curl`; реальное разрешение — в строке с FAIL ниже |
| Шлюз без готового адреса прокси | PASS | `tests/resolve.sh` в образе шлюза: завершение с ошибкой до установки firewall, capture eth0 = 0 пакетов, drops = 0, положительный контроль захвата (UDP на `192.0.2.1`) виден |
| Выходной IP/страна, DoT/DNS и kill/restart/recreate | FAIL | `proxy.example:1080` разрешился в `203.0.113.10` (документационные значения), но endpoint вернул HTTP 400 на SOCKS5 greeting; TUN-запрос сбросился, DoT получил SERVFAIL. Нужен настоящий SOCKS5 endpoint/порт |
| Активные соединения при смене страны/истечении результата | NOT RUN | Нужны реальный SOCKS5, контролируемый получатель и metadata capture |
| UDP | SKIP | Провайдер не проверен, внешний UDP намеренно блокируется; факт доставки не заявляется |
| IPv6 в полной цепочке | NOT RUN | sysctl/nft заданы, полный рабочий запуск не выполнен |
| Dev server Windows localhost, хостовый сервер, WebSocket/HMR, LAN | PARTIAL | Fixture подтвердил контейнер→host, Windows Orca→localhost и WebSocket/HMR при недоступном SOCKS5; опубликован только loopback. LAN-машина не проверялась |
| Mounts/владелец файлов/SSH cache/состояние после рестарта | PASS | `/tmp/claude-box-files-acceptance.log`: файлы проектов и `~/dev`, SSH fixture/cache, home/mise volumes и владельцы UID/GID 1000:1000; host Claude/gh auth не смонтированы. Отдельный новый mise volume подтвердил запись непривилегированным UID и сохранение после пересоздания |
| OAuth/gh/device ID / реальное отсутствие телеметрии | NOT RUN | Требуются действия владельца аккаунтов и сеть |
| Реальное продолжение прежней сессии из Orca | NOT RUN | Метаданные исходных JSONL 2.1.202 изучены без публикации разговоров; реальное продолжение требует OAuth и проверки целевой версии |
| MCP, в том числе Remnawave | NOT RUN | Отдельный MCP endpoint/команда и реквизиты не предоставлены |

## Повторение офлайн сетевых проверок

```bash
docker build -f Dockerfile.gateway -t claude-box-vpn-gateway .
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/firewall.sh:/test:ro" claude-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/resolve.sh:/test:ro" claude-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --entrypoint bash \
  -v "$PWD/tests/country.sh:/test:ro" claude-box-vpn-gateway /test
docker run --rm --read-only --cap-drop ALL --cap-add NET_ADMIN --cap-add MKNOD \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add CHOWN \
  --cap-add NET_BIND_SERVICE --cap-add KILL --device-cgroup-rule 'c 10:200 rwm' \
  --security-opt no-new-privileges --tmpfs /run --tmpfs /tmp \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --sysctl net.ipv4.ip_unprivileged_port_start=1024 \
  --entrypoint bash -v "$PWD/tests/tun.sh:/test:ro" claude-box-vpn-gateway /test
```

Country test использует только фиктивные ответы curl и проверяет реальный nft set, совпадение/несовпадение/восстановление и kernel expiry. Он не подтверждает геолокацию провайдера. NET_RAW выдаётся только тестовому tcpdump, не рабочим сервисам.

Для реальной сетевой приёмки нужен активный metadata-only capture на eth0 с проверенным положительным контролем (пакет наблюдаемого разрешённого подключения виден). Не сохраняйте SOCKS payload/пароли. Для каждого сценария из #1 фиксируйте отдельный PASS/FAIL/SKIP/NOT RUN. Недоступность проверки не означает успешную блокировку.
