# Claude Code через SOCKS5

Спецификация — [GitHub #1](https://github.com/tlsenjoyer/claude-box/issues/1).
Два основных сервиса: `vpn-gateway` (tun2socks, Unbound, nftables) и непривилегированный `claude-cli` с общим network namespace. Дополнительный процесс на хосте обслуживает приватный Unix-сокет для SSH, IPv4 ping и CLI Windows Orca. Docker daemon хоста намеренно доступен. Это среда с контролем штатного сетевого маршрута Claude, а не защита хоста от агента.

## Установка и запуск

Нужны WSL2, Linux Docker Engine/Compose, Python 3, TUN и nftables ядра. Docker daemon должен находиться на этом же хосте: используются абсолютные bind-пути и Unix-сокет. На хосте нужны `ping` и Windows Orca для соответствующих интеграций. Узел `/dev/net/tun` создаётся внутри шлюза; хостовый `/dev` не меняется. Нужна поддержка TUN ядром (`/sys/class/misc/tun/dev`); если драйвер доступен модулем, его загружает владелец хоста через `sudo modprobe tun`. Gateway получает MKNOD и cgroup-доступ только к устройству TUN 10:200.

```bash
test -r /sys/class/misc/tun/dev
docker version
docker compose version
mkdir -p "$HOME/.config/claude-box"
chmod 700 "$HOME/.config/claude-box"
cp .env.example "$HOME/.config/claude-box/.env"
chmod 600 "$HOME/.config/claude-box/.env"
# Заполните .env, затем добавьте каталог этого репозитория в PATH.
cd "$HOME/dev/мой-проект"
claude-box auth login
claude-box
```

Launcher находит инфраструктуру через свой реальный путь, включая symlink. Текущий проект и согласованное дерево `~/dev` монтируются по исходным абсолютным путям, UID/GID и группа Docker определяются автоматически. `PROJECTS_DIR` и `HOST_SSH_DIR` можно экспортировать в shell перед запуском. Домашний каталог целиком и его родители запрещены как mounts проектов. Каталог `~/.ssh` должен существовать: он подключается для чтения и записи, без копирования ключей. Это намеренный доступ к хостовым настройкам и known_hosts.

`CLAUDE_BOX_ENV` выбирает другой env-файл; `CLAUDE_BOX_NAME` меняет имя Compose-проекта/volumes. Не используйте `set -x` и `docker compose config` без `--quiet`: конфигурация содержит реквизиты. Launcher читает JSON конфигурации через pipe, не печатает его и сохраняет во временный файл только публикации портов.

## Прокси, DNS и страна

В `.env` задайте один из вариантов, заключив значение в одинарные кавычки при наличии `$` или `#`:

```dotenv
SOCKS5_PROXY='socks5://username:password@203.0.113.1:1080'
# Также: socks5://203.0.113.1:1080:username:password
EXPECTED_EXIT_COUNTRY=NL
TZ=Europe/Amsterdam
BOX_LOCALE=en_US.UTF-8
DEV_PORTS=3000,5173,8000
```

Специальные символы URI кодируйте percent-encoding. Старые `SOCKS5_HOST/PORT/USER/PASS` поддерживаются, когда `SOCKS5_PROXY` пуст. Для имени прокси обязателен `SOCKS5_BOOTSTRAP_IP`, полученный доверенным способом вне среды. Автоматического запроса к DNS хоста/Docker нет. При изменении адреса прокси обновите pin и перезапустите шлюз.

Unbound кэширует DNS и пересылает его по DoT на `1.1.1.1:853`/`1.0.0.1:853` с проверкой CA/имени Cloudflare. DoT проходит через TUN/SOCKS5; рекурсивный fallback выключен. Оба контейнера используют `127.0.0.1` в `/etc/resolv.conf`. Внешний UDP блокируется: возможности провайдера неизвестны, доставка UDP не подтверждена. TCP обязателен. IPv6 выключен в общем namespace и блокируется nft; настройки IPv6 хоста не меняются.

Пустой `EXPECTED_EXIT_COUNTRY` отключает только географическое ограничение. Иначе нужен uppercase ISO 3166-1 alpha-2. Каждые **30 секунд** через SOCKS5 запрашивается `https://1.1.1.1/cdn-cgi/trace` (таймаут 10 секунд); успешный результат допускает TCP в TUN на **90 секунд**. Разрешена смена IP в той же стране. Неизвестный результат не продлевает допуск; несовпадение немедленно снимает его. nft timeout закрывает выход даже при смерти проверяющего процесса. При закрытии также завершаются существующие TCP-соединения к SOCKS5 через `ss -K`; новый успешный результат восстанавливает допуск. Геолокация зависит от Cloudflare, периодическая проверка не доказывает страну каждого соединения.

Firewall устанавливается атомарно до старта дочерних процессов и рабочего сервиса. Внешний TCP к SOCKS5 разрешён только UID туннеля/проверки. При смерти туннеля, DNS или проверки supervisor завершает шлюз; правила не снимаются. Healthcheck проверяет процессы и DNS; кэш DNS может временно скрыть отказ прокси. После пересоздания шлюза старый сеанс может потерять связность: завершите его и запустите заново. Прямой fallback не разрешается.

SOCKS5 не шифрует собственную аутентификацию. Реквизиты находятся в environment шлюза и закрытых файлах tmpfs, не в argv; Docker admin может их читать. В рабочем процессе удаляются proxy-переменные любого регистра и `ANTHROPIC_BASE_URL`. Обязательные переменные отключения необязательного трафика, телеметрии и отчётов заданы в Compose.

## Прямые маршруты и разработка

OpenSSH использует системный `ProxyCommand host-connect`: приватный Unix-сокет передаёт поток хостовому TCP-соединению на любом порту. DNS назначения выполняется на хосте. Перед ретрансляцией проверяются SSH-баннеры обеих сторон; произвольный TCP на SSH-портах не получает разрешение firewall. `scp`, `sftp`, Ansible, sshnode и Git over SSH используют обычный OpenSSH внутри контейнера, поэтому локальные файлы и кеши остаются доступны. Пользовательские `ProxyCommand`/`ProxyJump` в SSH config имеют штатный приоритет OpenSSH; проверьте настройки проекта при приёмке. Git over HTTPS проходит через SOCKS5.

`ping` запускает настоящий хостовый IPv4 ping через тот же сокет, без TUN и синтетических ответов. `ping -6` запрещён. По IPv4 он работает при отказе SOCKS5. Имя сначала разрешается внутри контейнера через защищённый DNS; при отказе прокси проверка по имени может не работать. На хост передаётся только IPv4 без reverse lookup.

Временный каталог сокета имеет mode 0700, сокет 0600; сервер проверяет UID клиента. Он не слушает TCP и не публикуется в LAN. Другой контейнер без явно предоставленного mount не получает доступ. Доступ к Docker daemon позволяет намеренно обходить эти границы; это согласованное исключение.

Порты `DEV_PORTS` (1024–65535) публикуются только на **127.0.0.1 хоста**. Сервер в контейнере должен слушать `0.0.0.0`, например Vite с `--host 0.0.0.0`. Браузер Windows/Orca открывает `http://localhost:5173`; localhost forwarding WSL2 должен быть включён. WebSocket/HMR используют тот же порт. Ответы на входящие соединения помечаются conntrack и маршрутизируются через bridge, не через внешний SOCKS5.

Из контейнера сервер хоста доступен по адресу bridge gateway, показанному `ip -4 route show default dev eth0` (поле `via`), на одном из `DEV_PORTS`. Хостовый сервер должен слушать этот адрес; не публикуйте его на всю LAN. Произвольные LAN API/БД не разрешены.

## Claude, Java и инструменты

Образ устанавливает официальный **нативный** Claude Code и стандартный [ClawGod](https://github.com/0Chencc/clawgod), без собственных патчей или выбора только privacy-патчей. Приложение установлено в `/opt/claude`, отдельно от состояния `/home/claude`, поэтому существующий home volume не скрывает обновлённый исполняемый файл. Обновления выполняются пересборкой. ClawGod не гарантирует анонимность и не скрывает отправленное модели содержимое проектов.

Есть весь список CLI из #1, Docker CLI с Compose, Go/go fmt (команда `gofmt`), Node/npm/pnpm и `mise`. Java устанавливается через mise, базовая версия — Temurin 21; проект выбирает свою в `mise.toml`. Данные mise сохраняются отдельно. Для проекта:

```bash
# В контейнере, после проверки конфигурации проекта:
mise trust
mise install
mise exec -- java -version
./gradlew test  # Gradle через wrapper проекта
```

Системные locale/timezone настраиваются для обоих сервисов. Встроенный браузер не устанавливается. `BROWSER=true` и заглушки `xdg-open` отключают автооткрытие OAuth: скопируйте ссылку в свой внешний антидетект-браузер и верните код в CLI. Профиль браузера проект не меняет. `claude-box auth status` проверяет авторизацию.

Home volume сохраняет `.claude`, `.claude.json`, device ID, отдельную авторизацию `gh` и кеши. Хостовые Claude/GitHub credentials и credential helpers не монтируются. Git name/email берутся из текущих настроек пользователя; токены не копируются. Для отдельного входа GitHub запустите shell контейнера административной командой ниже и выполните `gh auth login --with-token` с вводом токена через stdin. Не передавайте токен в argv.

## Windows Orca и старые сессии

Команда `orca` в контейнере обращается к **Windows CLI** через хостовый Unix-сокет. Единственная установленная Orca обнаруживается в `/mnt/c/Users/*/AppData/Local/Programs/orca/resources/bin/orca.exe`; при нескольких установках экспортируйте `CLAUDE_BOX_ORCA` с точным Linux-путём к exe перед запуском. WSL interop должен работать на хосте. Никаких HTTP-мостов, новых LAN-портов и копий метаданных Orca не создаётся; используются штатные CLI и авторизация работающей Windows Orca.

Для диагностики в контейнере: `orca status --json`, `orca tab list --json`. Для существующего проекта можно вызвать `orca tab create --worktree path:/home/user/dev/проект --url about:blank`: Linux-селекторы `path:` и аргумент `repo add --path` переводятся в Windows/UNC через хостовый `wslpath`. Новый проект сначала зарегистрируйте штатной командой `orca repo add --path /home/user/dev/проект`; существующие записи не заменяются. Для команд конкретной страницы всегда используйте `--page` из списка. Это обращение к существующей Orca, не запуск второго браузера. Настройки языка/часового пояса браузера не меняются.

```bash
cd "$HOME/dev/проект"
claude-box --import-sessions --resume UUID
# Далее достаточно:
claude-box --resume UUID
```

Явный `--import-sessions` ищет transcripts текущего проекта в Linux `~/.claude/projects` и Windows `.claude/projects`, без выбора внутренних каталогов Orca. На хосте ничего не изменяется. UNC-пути WSL в полях cwd сопоставляются с Linux-путями. Переносятся JSONL, данные subagents и file-history, без файлов авторизации. Незавершённый JSONL и неоднозначный источник отклоняются. Полный bundle сначала копируется в volume, transcript публикуется последним; повторение не перезаписывает существующее продолжение. Оригинальная история остаётся исходной; дальше работайте с этой сессией в контейнере, двусторонней синхронизации нет.

Формат исходных сессий на этом хосте — Claude 2.1.202. Возможность реального продолжения выбранной сессии установленной версией нужно проверить с OAuth; тест копирования сам по себе этого не доказывает.

## Внешние MCP

Инструменты не содержат готовых подключений или токенов. Каждый MCP настраивается отдельно внутри сохраняемого home, например через `claude-box mcp add --transport http NAME https://YOUR-MCP-ENDPOINT`. Для stdio-сервера используйте его документированную команду и пакет; не устанавливайте случайный пакет с похожим названием.

Для Remnawave нужны отдельно адрес MCP-сервера/команда его запуска, адрес панели и API-токен из вашей панели. Следуйте документации выбранного MCP-сервера: panel API не является автоматически MCP endpoint. Храните реквизиты вне подключённых проектов, не в Git и не в отчётах. Проверьте подключение через `claude-box mcp list` и безопасную read-only операцию. HTTP-трафик MCP внутри среды идёт через SOCKS5; удалённый MCP-сервис делает свои запросы из своей сети.

## Остановка и восстановление

Закройте сеанс. Для команд Compose из каталога инфраструктуры:

```bash
export WORKSPACE_DIR="$PWD" HOST_BRIDGE_DIR=/tmp
C=(docker compose --env-file "$HOME/.config/claude-box/.env" -f "$PWD/docker-compose.yml" -p "${CLAUDE_BOX_NAME:-claude-box}")
"${C[@]}" down
# Для shell в работающем сеансе из другого терминала:
docker ps --filter label=com.docker.compose.service=claude-cli
docker exec -it CONTAINER_ID bash
```

`down` сохраняет named volumes. `down --volumes` намеренно удаляет авторизацию, продолженные сессии и mise: для обычной остановки его применять нельзя. После смены UID/GID требуется явный перенос владельца volumes. Секреты в volumes доступны администратору Docker. При резервном копировании остановите сеансы и сохраните оба volumes средствами Docker.

## Проверки

```bash
python3 tests/check.py
python3 tests/integrations.py
bash -n entrypoint.sh claude-box claude-entrypoint.sh tests/*.sh
docker run --rm --read-only --cap-drop ALL --cap-add NET_ADMIN --cap-add MKNOD \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add CHOWN \
  --cap-add NET_BIND_SERVICE --cap-add KILL --device-cgroup-rule 'c 10:200 rwm' \
  --security-opt no-new-privileges --tmpfs /run --tmpfs /tmp \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --sysctl net.ipv4.ip_unprivileged_port_start=1024 \
  --entrypoint bash -v "$PWD/tests/tun.sh:/test:ro" claude-box-vpn-gateway /test
```

Установку полного CLI отдельно проверяет `tests/installed.sh`; сетевые проверки `tests/firewall.sh`, `tests/country.sh` и `tests/tun.sh` требуют Docker и выполняются отдельно. Файловые/сетевые интеграционные проверки не запускаются при обычном старте и не создают пробные файлы в проектах. Результаты и оставшаяся реальная приёмка — [CHECKS.md](CHECKS.md). Сборка образа не означает завершённую сетевую приёмку.
