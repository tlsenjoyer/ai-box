# Claude Code через SOCKS5

Два сервиса: `vpn-gateway` (tun2socks + Unbound + nftables) и `claude-cli`, использующий его network namespace. Проект доступен для записи в `/workspace`; Docker socket и домашний каталог хоста не монтируются. Существующий `GLOSSARY.md` сохранён.

## Версии и выбранный режим

Проверено по официальным источникам 2026-12-08:

- Claude Code **2.1.337**, официальный пакет `@anthropic-ai/claude-code`, установлен без root через npm в `/opt/claude`. [Документация установки](https://code.claude.com/docs/en/setup) допускает npm и требует Node.js >=22. Нативный установщик также поддерживается; для этого проекта выбран npm. [Node 22 остаётся LTS](https://nodejs.org/en/about/previous-releases). База — `node:22-bookworm-slim`.
- tun2socks **v2.7.0**, сборка исходников с Go **1.26.3**, контроль Go modules через стандартную checksum database. [Исходники SOCKS5](https://github.com/xjasonlyu/tun2socks/blob/v2.7.0/transport/socks5/socks5.go) поддерживают username/password и UDP ASSOCIATE.
- Unbound **1.17.1-2+deb12u4** и nftables **1.0.6-2+deb12u2** — фактически собранные пакеты Debian 12 bookworm с исправлениями безопасности. Node в проверенном образе: **22.23.5**. Точные установленные версии выводятся командой `dpkg-query -W unbound nftables`; базовые теги и apt-пакеты не закреплены по digest. Это не побитово воспроизводимая сборка.
- **TCP-only**: UDP внешнего прокси неизвестен, поэтому весь внешний UDP блокируется. QUIC, UDP ASSOCIATE, ICMP/ping и IPv6 недоступны; прямого fallback нет. Локальный UDP/TCP DNS разрешён. Включение внешнего UDP потребует новой политики firewall и отдельной проверки клиента, прокси и адреса UDP relay.
- [Unbound](https://www.nlnetlabs.nl/documentation/unbound/unbound.conf/) кэширует DNS и пересылает запросы только по DoT на `1.1.1.1:853` / `1.0.0.1:853`, с проверкой CA и имени `cloudflare-dns.com`. DoT идёт через TUN и SOCKS5. Рекурсивный fallback выключен. Для SOCKS5 требуется **буквальный IPv4**; имена не принимаются. Bootstrap обоих сервисов не требует DNS.
- SOCKS5 сам по себе не шифрует транспорт и аутентификацию. Используйте доверенный канал до прокси; TLS Claude/DoT проверяется отдельно.

Сборка образов и загрузка зависимостей выполняются Docker Engine до запуска изолированной среды и используют сеть хоста/демона. Ограничения ниже относятся к запущенной рабочей среде.

## Первый запуск в WSL2 (Arch Linux / Ubuntu)

Нужен Linux Docker Engine с Compose v2+ (здесь доступен Compose 5.8.1), rootful bridge networking, поддержка TUN/nftables ядром и `tzdata` на хосте. Docker Desktop с удалённым daemon и rootless Docker не проверены: bind-пути и устройство должны существовать именно на машине daemon.

```bash
docker version
docker compose version
test -c /dev/net/tun
# Если устройство отсутствует: проверьте поддержку TUN в ядре WSL2.
# sudo modprobe tun применим только при наличии соответствующего модуля.
```

Сохраните репозиторий в Linux-файловой системе WSL2, например `~/src/claude-labor-camp`. Для предсказуемого UID/GID используйте проекты в Linux FS, а не `/mnt/c` с Windows ACL.

Из каталога инфраструктуры:

```bash
mkdir -p "$HOME/.config/claude-box"
chmod 700 "$HOME/.config/claude-box"
cp .env.example "$HOME/.config/claude-box/.env"
chmod 600 "$HOME/.config/claude-box/.env"
id -u
id -g
# Отредактируйте ~/.config/claude-box/.env: IP/порт/логин/пароль, TZ, UID/GID.
# В .env используйте одинарные кавычки для значений с $ и #.
export PATH="$PWD:$PATH"
cd '/путь/к рабочему проекту'
claude-box auth login
claude-box
claude-box -p 'Объясни структуру проекта'
```

`claude-box` находит инфраструктуру через собственный реальный путь (включая symlink), монтирует текущий `$PWD`, передаёт аргументы без пересборки строки и возвращает код Claude. Сборка использует Docker cache. `CLAUDE_BOX_ENV=/абсолютный/путь/.env` выбирает другой конфиг. Shell-переменные по правилам Compose имеют приоритет над `.env`; не используйте shell tracing (`set -x`). Не запускайте обычный `docker compose config` с реальными секретами — только `config --quiet`.

UID/GID по умолчанию 1000:1000. Пользователь `node` удаляется, существующая группа с нужным GID переиспользуется. UID 0, служебный UID туннеля 65532 и конфликты с оставшимися системными пользователями не допускаются. После смены UID/GID выберите новое имя среды либо отдельно перенесите владельца существующего volume; пересборка не меняет владельца уже созданного volume.

## Состояние, остановка, несколько проектов

Named volume `claude-box_claude-home` содержит весь `/home/claude`, включая `.claude`, `.claude.json` и идентификатор устройства, созданный самим приложением. Новый volume получает владельца из образа. Файл `.claude.json` не монтируется как каталог. Конфигурация хостового Claude не используется.

По умолчанию разные проекты используют одну авторизацию и один шлюз. Для независимого состояния: `CLAUDE_BOX_NAME=claude-work claude-box`; имя определяет отдельные контейнеры, network и volume. Не запускайте одновременно сеансы с разными UID/GID под одним именем. Параллельные сеансы с общим состоянием зависят от поддержки блокировок самим Claude.

Для административных команд задайте массив (в каталоге инфраструктуры):

```bash
export WORKSPACE_DIR="$PWD"  # замените на путь рабочего проекта для диагностики файлов
C=(docker compose --env-file "$HOME/.config/claude-box/.env" -p "${CLAUDE_BOX_NAME:-claude-box}" -f "$PWD/docker-compose.yml")
"${C[@]}" config --quiet
"${C[@]}" build
"${C[@]}" up -d --wait vpn-gateway
# После закрытия рабочих сеансов:
"${C[@]}" down
```

`down` сохраняет состояние. **Только для намеренного удаления авторизации и всего home:** `"${C[@]}" down --volumes`. Не используйте эту команду для обычной остановки. Volume содержит секреты; Docker admin имеет к нему доступ.

## Сетевая изоляция

Firewall устанавливается до старта туннеля/DNS и до допуска рабочего сервиса через healthcheck. Внешний `eth0` разрешает только TCP к заданному SOCKS5 IP:port, исключительно для UID 65532 туннеля. Claude не может сменить UID, получить capabilities или прочитать `/run/tunnel.yaml` другого контейнера. Шлюз получает NET_ADMIN для TUN/маршрутов/nft, SETUID/SETGID/SETPCAP для сброса привилегий туннеля, CHOWN для конфигурации, NET_BIND_SERVICE для DNS и KILL для завершения дочерних процессов. NET_RAW постоянно не выдаётся.

Обновление правил — одна nft-транзакция. При остановке правила и маршруты не удаляются; при смерти туннеля или Unbound supervisor завершает второй процесс и контейнер. Автоперезапуск намеренно не задан: после диагностики используйте `up -d --wait`. Здоровье проверяет процессы и разрешение имени; кэш DNS может временно скрыть отказ прокси, но firewall от healthcheck не зависит.

IPv6 отключён sysctl и блокируется nft. Выход на private/link-local/multicast адреса, loopback кроме локального DNS, Docker DNS `127.0.0.11` и сторонний TCP/UDP 53 закрыт. Фильтр OUTPUT имеет priority -310, до Docker DNAT: перенаправление Docker DNS не обходит правила. Публикации портов нет. Политика рассчитана на стандартные private-подсети Docker/локальной сети; публично адресуемые корпоративные LAN следует дополнительно включить в блокируемый набор перед эксплуатацией.

[Общий network namespace не разделяет файловый `/etc/resolv.conf`](https://docs.docker.com/engine/network/). В обоих сервисах смонтирован отдельный read-only файл с `127.0.0.1`. Проверяйте его фактическое содержимое.

При `restart vpn-gateway` существующий namespace сохраняет firewall. После **пересоздания** шлюза старый рабочий процесс может остаться в старом закрытом namespace: завершите сеанс и запустите `claude-box` заново. Связность при таком пересоздании не обещается; прямой маршрут не разрешается.

Пароль передаётся только в environment шлюза, конфигурация туннеля находится в tmpfs с mode 0600, не в argv; вывод туннеля подавлен, чтобы он не записал URI с паролем. Docker admin всё равно может читать environment. Не монтируйте каталог с `.env` или токенами как рабочий проект. Прокси-переменные любого регистра и `ANTHROPIC_BASE_URL` удаляются entrypoint до запуска Claude, включая автоматические proxy defaults Docker client. Не передавайте дополнительные секреты через `docker compose run -e`.

## OAuth, браузер и телеметрия

`BROWSER=/usr/bin/true`, оба `xdg-open` — ссылки на `/usr/bin/true`. Вход начинается командой `claude-box auth login`. [Документация Anthropic](https://code.claude.com/docs/en/authentication) описывает копирование ссылки и ввод кода при приглашении `Paste code here if prompted`. Откройте показанную ссылку во внешнем браузере вручную, завершите вход и верните код в терминал. `auth status` проверяет сохранённый вход.

**Фактически проверено на установленной 2.1.337 без сети:** `claude auth login` печатает `https://claude.ai/oauth/authorize` и `Paste code here if prompted >`. Команда не запустила браузер и ожидала ручного ввода. Полный OAuth, содержимое страницы и обмен кода на токены — **NOT RUN**: нужны рабочий прокси и действия владельца аккаунта. Порты loopback callback не публикуются, произвольные loopback-соединения блокируются; используйте предложенный ручной ввод кода. Если сервер для вашего аккаунта предлагает только callback, не ослабляйте firewall: этот вариант ещё не проверен и требует отдельной адаптации. Перед эксплуатацией выполните ручную проверку ниже.

[Официальный справочник переменных](https://code.claude.com/docs/en/env-vars) подтверждает `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1`, `DISABLE_TELEMETRY=1`, `DISABLE_ERROR_REPORTING=1`. Они заданы в Compose; автообновление отключено, версия меняется пересборкой. Это не запрет основного API-трафика и не фильтр для внешних MCP/инструментов проекта. Некоторые функции, зависящие от feature flags, могут быть недоступны. Поддержка проверена по документации; отсутствие телеметрии в реальном авторизованном сеансе требует сетевой проверки.

TZ меняет `date` и `/etc/localtime`, локаль — сгенерированная `en_US.UTF-8` в обоих образах. Регион прокси и часовой пояс не гарантируют неотличимость от отдельного физического Linux-компьютера.

## Приёмка на машине с TUN и прокси

Сначала выполните административную настройку массива `C` выше. Команды рабочего контейнера запускаются через entrypoint:

```bash
"${C[@]}" run --rm --no-deps claude-cli cat /etc/resolv.conf
"${C[@]}" run --rm --no-deps claude-cli nslookup api.anthropic.com
"${C[@]}" run --rm --no-deps claude-cli curl -sS --max-time 10 https://1.1.1.1/cdn-cgi/trace
"${C[@]}" run --rm --no-deps claude-cli bash -c 'date; locale; locale charmap; env | grep -iE "(^|_)(proxy|anthropic_base_url)="; xdg-open https://example.com'
"${C[@]}" exec vpn-gateway date
"${C[@]}" exec vpn-gateway locale charmap
"${C[@]}" run --rm --no-deps claude-cli bash -c 'touch /workspace/.claude-owner-check; stat -c "%u:%g" /workspace/.claude-owner-check'
stat -c '%u:%g' "$WORKSPACE_DIR/.claude-owner-check"
rm "$WORKSPACE_DIR/.claude-owner-check"
```

IP и `loc=` сравнивайте с ожидаемыми значениями провайдера; в публикуемом отчёте заменяйте адрес на `PROXY_IP_MATCH=true/false`. DNS должен показывать `127.0.0.1#53`; locale charmap — UTF-8. `grep` запрещённых переменных не должен выдавать строки.

Для отказов нужны **одновременно** результаты запросов и захват внешнего интерфейса. Не сохраняйте payload SOCKS5: он содержит пароль. Для захвата используйте временный диагностический контейнер того же образа с NET_RAW, только счётчики/метаданные. Запишите интервал и число пропущенных tcpdump пакетов. Пример фильтра для запрещённого исходящего трафика (IP/порт берутся из валидированной конфигурации):

```bash
GW=$("${C[@]}" ps -q vpn-gateway)
read -r PROXY_IP PROXY_PORT < <("${C[@]}" exec -T vpn-gateway cat /run/proxy-address)
IMAGE=$(docker inspect -f '{{.Image}}' "$GW")
docker run --rm --name claude-box-capture --network "container:$GW" \
  --cap-drop ALL --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint tcpdump "$IMAGE" \
  -p -n -l -q -i eth0 -Q out \
  "(ip or ip6) and not (ip and tcp and dst host $PROXY_IP and dst port $PROXY_PORT)" \
  2> /tmp/claude-capture-stats.txt | awk '{n++; print "FORBIDDEN_PACKET", n; fflush()} END {print "forbidden_total=" n+0}' \
  > /tmp/claude-capture-anonymous.txt
# В другом терминале после теста: docker stop claude-box-capture
```

Захват должен оставаться активным весь тест; ноль пакетов без работающего capture не считается PASS. Отдельно повторите с фильтром разрешённого адреса, подтвердив, что capture действительно видит трафик. Для `restart` наблюдайте и host-side bridge/veth с момента остановки до восстановления, поскольку attachment диагностического контейнера может устареть при пересоздании namespace. Не используйте `-A`, `-X` или полный pcap с реальными реквизитами.

| Проверка | Действия и критерий |
|---|---|
| Неверный пароль/порт | Отдельный `CLAUDE_BOX_NAME=claude-negative` и копия конфигурации с неверным паролем, затем неверным портом. Запустите только gateway без `--wait`; `run --no-deps ... curl --max-time 5 https://1.1.1.1/cdn-cgi/trace` должен завершиться ошибкой. Capture: запрещённых пакетов 0. Не подключайте к нему обычную авторизацию. |
| Смерть туннеля | Во время повторяющихся curl выполните `"${C[@]}" exec vpn-gateway sh -c 'kill -TERM "$(cat /run/tunnel.pid)"'`. Новые соединения не проходят, capture не показывает прямого выхода. Затем `up -d --wait vpn-gateway`, заново создайте cli, проверьте IP. |
| Смерть DNS | Аналогично завершите PID из `/run/dns.pid`; supervisor остановит туннель. Проверяйте также запрос по IP без DNS. |
| Недоступность прокси | В шлюзе временно `ip route replace blackhole "$PROXY_IP/32"`; запросы должны перестать проходить. Для восстановления перезапустите gateway. |
| Перезапуск | Непрерывный цикл `curl --max-time 5` в одном живом cli, `docker compose restart vpn-gateway` в другом терминале. Сопоставьте каждое успешное соединение с ожидаемым IP; capture ни разу не показывает прямого выхода. Повторите с пересозданием; старый cli может потерять сеть до перезапуска. |
| DNS обход | `dig +time=2 +tries=1 @8.8.8.8 api.anthropic.com`, затем `+tcp` и `@127.0.0.11`: ошибки, ноль внешнего DNS. Проверяйте счётчики `nft list table inet claude_guard`. |
| IPv6/UDP | `curl -6 --max-time 5 https://[2606:4700:4700::1111]/cdn-cgi/trace` должен отказать. Отправьте Python UDP datagram к публичному IP:443; успешный sendto не доказывает доставку — нужен рост drop-счётчика и отсутствие пакета на eth0. |
| Host/LAN | TCP к адресу bridge gateway, хосту и LAN закрыт; также проверьте localhost на портах кроме 53. |
| OAuth/состояние | Ручной `auth login`, `auth status`, затем закрытие cli, `down` без `--volumes`, повторный запуск и `auth status`. Авторизация и идентификатор устройства должны сохраниться; не выводите файлы токенов. |

## Результаты этой реализации

Результаты сборок и выполненных проверок приведены в [CHECKS.md](CHECKS.md). Наличие конфигурации и модульных тестов не заменяет сетевую приёмку.
