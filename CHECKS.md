# Приёмка обновлённой #1 — 2026-12-09

Среда: WSL2, Docker Engine 29.10.1; на хосте `/dev/net/tun` отсутствует, gateway создаёт узел только внутри контейнера. Реальные SOCKS5-реквизиты и пользовательский OAuth не использовались. Внешняя приёмка пока не завершена.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Python и shell syntax | PASS | `py_compile` по Python-файлам, `bash -n` по entrypoints/shell tests и `shellcheck -S warning` по всем shell-скриптам репозитория: 0 ошибок и 0 предупреждений (2026-12-13; исправлены SC1007 в `tests/blocked.sh` и `tests/resolve.sh`) |
| Контракты конфигурации/environment | PASS | `tests/check.py`: URI, шлюз не разрешает имя, country validation, очистка environment (launcher — `tests/launcher.py`) |
| Локальный транспорт хостовых команд | PASS | Фикстура Unix-сокета: stdin/stdout/stderr, exit 37; это не сетевая приёмка SSH |
| Импорт сессий | PASS | Фикстуры prepare/install, subagents, повторный запуск сохраняет продолжение и оригинал, оборванный JSONL отклоняется |
| Закрытая политика firewall | PASS | В отдельном gateway namespace без TUN: прямые TCP/UDP/Docker DNS заблокированы; вырос drop counter, capture на eth0 = 0, drops = 0; повторная установка правил проходит |
| Country state machine | PASS | Фиктивные ответы curl: совпадение, несовпадение, смена IP/восстановление; реальный nft lease истекает без проверяющего процесса |
| Сборка gateway | PASS | Обновлённый образ собран локально |
| Запуск шлюза с TUN | PASS | `tests/tun.sh` с Compose-equivalent capabilities/device rule: Mihomo подключён к `tun0` через переданный fd, работает с UID 65532 без effective capabilities, маршрут через `tun0`, IPv6 выключен |
| Маршрут Mihomo через управляемый SOCKS5 и отказ без утечек | PASS | `tests/mihomo.py`: Docker-шлюз отправляет HTTP через локальный аутентифицированный SOCKS5; после остановки SOCKS5 HTTP и DNS блокируются, на `eth0` нет исходящих TCP/UDP-пакетов к другим адресам. К прокси в той же подсети Docker пакеты идут напрямую по `eth0` |
| Сборка рабочего образа / ClawGod / mise Java / весь CLI | PASS | `tests/installed.sh`: установлен стандартный ClawGod/native Claude, Java и Go запускаются без сети от непривилегированного UID; обязательные CLI и Docker Compose доступны |
| Windows Orca CLI с хоста WSL | PASS | Найден работающий exe; `status --json` сообщил доступный desktop runtime 1.4.298. Пользователь сообщил версию приложения 1.4.301; обновление не выполнялось |
| Браузер Orca из контейнера | PASS | Контейнер создал страницу в существующей Orca и выполнил JavaScript; `/tmp/claude-box-orca-browser-test.log`. Внешняя Orca не обновлялась |
| Изоляция Orca от постороннего контейнера | PASS | `docker run --rm --entrypoint /usr/local/bin/orca ai-box-agent status --json` без mount `/run/ai-box-host/control.sock` завершился с `FileNotFoundError` (2026-12-13) |
| Реальные SSH 22/40000/50000/произвольный, scp/sftp/Ansible/sshnode/Git SSH | NOT RUN | Через `host-connect` (`-F /etc/ssh/ssh_config`) проверен handshake на портах 22 и 443 (2026-12-13; замечено, что пользовательский `ProxyCommand` в `~/.ssh/config` перекрывает `/etc/ssh/ssh_config.d/ai-box.conf`); `scp`/`sftp`/Ansible/40000/50000 и контролируемый получатель не проверялись |
| ICMPv4 Echo на получателе и при отказе SOCKS5 | NOT RUN | `/usr/local/bin/ping -c 2 1.1.1.1` прошёл через хостовый маршрут (2/2, RTT 25.5 ms, 2026-12-13); поведение при отказе SOCKS5 и на контролируемом получателе не проверялось |
| Разрешение имени SOCKS5 на хосте (детерминированный выбор, игнор внешнего адреса, ошибка при устаревшей настройке) | PASS | `tests/check.py` через публичный запуск launcher с поддельными `docker`/`curl` (наименьший адрес, сохранение текущего, игнор внешнего `SOCKS5_RESOLVED_IP`, ошибка на `SOCKS5_BOOTSTRAP_IP`/`SOCKS5_RESOLVED_IP`); реальный DoH-запрос `proxy-resolve.py` к `https://1.1.1.1/dns-query` для `one.one.one.one` подтвердил детерминированный выбор `1.0.0.1`, сохранение текущего `1.1.1.1` и сброс устаревшего значения (2026-12-13) |
| Шлюз без готового адреса прокси | PASS | `tests/resolve.sh` в образе шлюза: завершение с ошибкой до установки firewall, capture eth0 = 0 пакетов, drops = 0, положительный контроль захвата (UDP на `192.0.2.1`) виден |
| Выходной IP/страна, DoT/DNS и kill/restart/recreate | PASS | Реальный запуск `agy` (2026-12-13): выход через SOCKS5 (`loc=US`, реальные адреса не публикуются), DoT DNS (`127.0.0.1`, `example.com` -> `NOERROR`), metadata-only capture на `eth0` шлюза с положительным контролем (`curl https://example.com`, 10 пакетов, 0 drops) показал 100% трафика только к SOCKS5-endpoint. Отдельный `docker kill` + `docker start` временного `ai-box-vpn-gateway` с локальным SOCKS5 подтвердил восстановление `ai_guard`, `tun0` и трафика |
| DNS-over-HTTPS через прокси, пропускающий только 80/443 | PASS | `ai-box --check` профиля 10 раз подряд (2026-12-29): `DNS: ok` в каждом запуске. `tests/slow-dns.sh`: ответ upstream через 1 с дожидается, на один запрос уходит один upstream-запрос. Без `infra-cache-min-rtt` Unbound повторял запрос через ~0,38 с и проверка DNS иногда падала |
| Активные соединения при смене страны/истечении результата | PASS | Временный `ai-box-vpn-gateway` + локальный SOCKS5 echo-сервер (2026-12-13): открытое TCP-соединение через `tun0` передавало данные при активном `country_allowed` и оборвалось после истечения 1s kernel lease |
| UDP | SKIP | Провайдер не проверен, внешний UDP намеренно блокируется; факт доставки не заявляется |
| IPv6 в полной цепочке | PASS | В реальном рабочем запуске `agy` (2026-12-13): `disable_ipv6=1`, IPv6-адресов нет, `curl -6` немедленно отказал за 2 ms (`Couldn't connect to server`) |
| Dev server: прежний механизм `DEV_PORTS` | SKIP | Заменён автопробросом (#2), см. таблицу «Приёмка #2» |
| Mounts/владелец файлов/SSH cache/состояние после рестарта | PASS | `/tmp/claude-box-files-acceptance.log`: файлы проектов и `~/dev`, SSH fixture/cache, home/mise volumes и владельцы UID/GID 1000:1000; host Claude/gh auth не смонтированы. Отдельный новый mise volume подтвердил запись непривилегированным UID и сохранение после пересоздания |
| OAuth/gh/device ID / реальное отсутствие телеметрии | NOT RUN | Требуются действия владельца аккаунтов и сеть |
| Реальное продолжение прежней сессии из Orca | NOT RUN | Метаданные исходных JSONL 2.1.202 изучены без публикации разговоров; реальное продолжение требует OAuth и проверки целевой версии |
| MCP, в том числе Remnawave | PASS | 2026-12-14, MCP-серверы хоста из `host-mcp.json`: в профиле `agy` на новом образе `initialize` к Remnawave (`host-mcp remnawave`, сокет systemd) и к Telegram (`127.0.0.1:8765` в профиле → `127.0.0.1:8765` хоста) вернул `serverInfo`; реальный `agy -p` увидел оба сервера (79 и 67 инструментов) через плагин. Claude Code: серверы зарегистрированы, вызов из сессии на новом образе не проверялся |

## Приёмка #2 — профили `ai-box`

Реальные аккаунты, SOCKS5 и OAuth не использовались; значения в тестах — документационные (`203.0.113.0/24`, `proxy.example`).

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Переименование: команда, каталог настроек, переменные, имена в образах/Compose | PASS | `tests/launcher.py` запускает `ai-box` с поддельным `docker`; `tests/check.py` вызывает настоящий `docker compose config` (образы общие у разных проектов); `tests/firewall.sh`, `resolve.sh`, `country.sh`, `tun.sh` прошли в образе шлюза с таблицей `ai_guard`. Сборка рабочего образа после переименования — NOT RUN |
| Создание профиля: шаблон, права 600/700, редактор, отказ при существующем имени, недопустимые имена (в т.ч. заглавные) и агент | PASS | `tests/launcher.py` (`--new`) |
| Обязательные `AGENT`/`PROJECTS_DIR`, раскрытие `~/`, запрет домашнего каталога и его родителей | PASS | `tests/launcher.py`; сообщение называет настройку |
| Общий прокси: запрет в одном агенте, разрешение разным агентам и по `ALLOW_SHARED_PROXY`, без вывода реквизитов | PASS | `tests/launcher.py` |
| Постоянный, различный и переопределяемый hostname | PASS | `tests/launcher.py` (значение, передаваемое Compose; файл состояния вне env-файла) |
| Наследование hostname агентским контейнером при `network_mode: service:` | PASS | Реальный Docker 29.10.1: контейнер с `--network container:…` получил hostname целевого контейнера |
| Агент коммитит от git-идентичности хоста; удалённые `GIT_NAME`/`GIT_EMAIL` в профиле останавливают запуск | PASS | `tests/launcher.py` |
| Передача аргументов агенту, отказ импорта сессий для Antigravity CLI | PASS | `tests/launcher.py` |
| Список без TTY и подсказка без профилей | PASS | `tests/launcher.py` |
| Интерактивный выбор: порядок, выделение, три набора клавиш, Enter, отмена, закрытие терминала, неизвестные escape-последовательности | PASS | `tests/launcher.py` под псевдотерминалом |
| Launcher передаёт `COMPOSE_PROJECT` как имя Compose-проекта | PASS | `tests/launcher.py` |
| `ai-box --down ИМЯ` останавливает проект профиля без `--volumes`; обнаружение общего SOCKS5 для URI и старых полей `SOCKS5_*` | PASS | `tests/launcher.py`; реальный `down` несуществующего проекта вернул 0 |
| Реальное подключение существующих volumes `claude-box_*` через `COMPOSE_PROJECT=claude-box` | PASS | Реальный `docker compose -p claude-box` (2026-12-13) примонтировал заранее созданные тома `claude-box_claude-home` и `claude-box_mise-data` с контрольными файлами (прежних реальных томов на хосте нет; временные тома удалены) |
| Сохранение авторизации и сессий после переименования | NOT RUN | Нужны реальный аккаунт и прежние volumes |
| Автопроброс: сервер на loopback и на всех интерфейсах появляется на `127.0.0.1` хоста и снимается после остановки | PASS | `tests/ports.py` (реальный Docker, настоящий образ шлюза); слушатель хоста только на `127.0.0.1` |
| Автопроброс: потоковая передача 1 МиБ, push от сервера, half-close (как WebSocket/HMR) | PASS | `tests/ports.py` |
| Занятый порт хоста ожидает и пробрасывается автоматически после освобождения | PASS | `tests/ports.py` |
| Служебные порты (DNS шлюза, служебный порт проброса) не пробрасываются | PASS | `tests/ports.py`: оба порта реально слушают в шлюзе, в состоянии моста их нет |
| Первый занявший порт хоста профиль сохраняет его, второй ждёт и берёт после освобождения | PASS | `tests/ports.py` (два шлюза, два моста) |
| Служебный процесс проброса отказывает на служебные порты | PASS | `tests/ports.py` |
| Служебный порт проброса доступен только с адреса хоста на bridge | PASS | `tests/ports.py`: хост подключается (положительный контроль), соседний контейнер — нет; однократная ручная проверка: убрать `ip saddr $router` из правила — тест падает (в репозитории не автоматизировано) |
| Порты хоста закрыты по умолчанию и открыты только перечисленные в `HOST_PORTS` | PASS | `tests/ports.py` проверяет правила шлюза с отдельным контейнером в роли маршрутизатора. На хосте Omarchy UFW блокировал вход на случайные тестовые порты даже при разрешении в шлюзе (2026-12-15) |
| Порты Docker-контейнеров хоста на `localhost` агента: передача данных, повторный `docker run -p` на том же порту, отказ для `BLOCKED_DOCKER_PORTS` и неопубликованных портов, приоритет своего сервера | PASS | `tests/ports.py`, `tests/integrations.py`; `psql -h localhost` к `postgres:18-alpine` из рабочей среды, в том числе 20 одновременных клиентов (2026-12-23). Одиночный запрос прошёл и в собранном образе с настоящим `agent-entrypoint`; новый сеанс через `ai-box` не запускался |
| Состояние моста удаляется при остановке; `ai-box --ports`: активные, ожидающие, устаревшее состояние, ошибка моста | PASS | `tests/ports.py`, `tests/launcher.py` |
| `DEV_PORTS` отклоняется с указанием замены; `HOST_PORTS` проверяется и передаётся шлюзу; launcher не добавляет публикацию портов в Compose | PASS | `tests/launcher.py`, `tests/check.py` (разбор `HOST_PORTS`); в `docker-compose.yml` нет `ports:` |
| Проброс на Windows `localhost` из браузера Windows/Orca | PASS | HTTP-сервер на `127.0.0.1:18765` внутри контейнера автоматически пробросился на `localhost:18765` Windows; Windows Orca открыла страницу и `orca eval` вернул содержимое (2026-12-13) |
| Блокировка доменов: домен и поддомены получают REFUSED, другие имена и «соседний» домен — нет, пустой список ничего не блокирует | PASS | `tests/blocked.sh` в образе шлюза (настоящий Unbound) |
| `BLOCKED_DOMAINS`: проверка значения (без внедрения конфигурации Unbound), умолчание для `agy` и для Claude Code (`datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com`), явный пустой отключает, видно в шаблоне | PASS | `tests/check.py`, `tests/launcher.py`; действие самого отказа проверено отдельной строкой выше |
| Профиль `agy` запускает `agy` и передаёт ему аргументы; импорт сессий для него отклоняется с ошибкой | PASS | `tests/launcher.py` (поддельный `docker`) |
| У Antigravity CLI те же доступы к проектам, SSH, Docker и Orca, что у Claude Code: окружение запуска | PASS | Реальный `launch()` с двумя временными профилями (`agy` и Claude Code) и одним набором проверок внутри контейнера: тот же пользователь, запись и `git commit` в каталоге проекта, `docker version` через сокет, читаемый `~/.ssh/config`, `host-connect` на месте, вывод совпал. Различались только hostname профилей и отказ DNS для `play.googleapis.com`/`o1.ingest.sentry.io` у `agy` (то, что и должно различаться). Orca в этой проверке не отвечала (`Host integration failed`) у обоих: на этом Linux-хосте нет Windows Orca; SSH-агент в контейнер не пробрасывается у обоих |
| Реальный сеанс `agy`, в котором агент сам пользуется SSH, Docker и Orca | PASS | Реальный сеанс `agy` (2026-12-13): `docker`/`docker compose` через сокет хоста, Windows Orca (`status --json` 1.4.308, создание/навигация/eval/закрытие вкладки), SSH через `host-connect` на портах 22 и 443 (отмечено: пользовательский `ProxyCommand` в `~/.ssh/config` перекрывает `/etc/ssh/ssh_config.d/ai-box.conf`) |
| `ai-box ПРОФИЛЬ --version` с профилем `agy` через настоящий launcher (шлюз, прокси из `.env`, общий netns) | PASS | Напечатана `1.5.28`, код возврата 0; временные профили, контейнеры и тома удалены |
| Antigravity CLI 1.5.28: архив релиза совпал с SHA-512 из официального манифеста, бинарник запускается (`--version`), без входа обращается к `play.googleapis.com` | PASS | Разовая проверка вне репозитория: архив распакован в отдельный каталог и запущен в Docker-сети без выхода наружу с журналом DNS. Имена `AGY_CLI_DISABLE_AUTO_UPDATE` и `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` найдены в бинарнике; значения взяты из официальной страницы поиска неисправностей и отчётов сторонних проектов |
| Блок установки Antigravity CLI из `Dockerfile.agent` в урезанном образе (проверки выполнены от непривилегированного пользователя, сборка — от root): SHA-512 проверен при сборке, `agy --version` равна закреплённой, бинарник в `/opt/agy` вне home и недоступен на запись, автообновление выключено, файловое хранение токена включено; неверная контрольная сумма ломает сборку | PASS | Разовая проверка: блок и проверки из `tests/installed.sh` взяты из репозитория и выполнены в образе `debian:bookworm-slim` |
| Полная сборка образа агента и весь `tests/installed.sh` (команды, Claude/ClawGod, Java, Go, Antigravity CLI) | PASS | `docker build -f Dockerfile.agent -t ai-box-agent .` (код 0), затем `tests/installed.sh` в образе без сети: `PASS: required commands, standard ClawGod/native Claude, pinned Antigravity CLI outside home, UTF-8, nonroot Java/Go` |
| Адрес приёма ошибок Sentry | PASS | За ~3 ч реальных залогиненных сеансов `agy` (логи `/home/claude/.gemini/antigravity-cli/log/cli-*.log`, 2026-12-13) обращений к Sentry (ни к `sentry.io`, ни к другому домену) не наблюдалось; `play.googleapis.com`, `sentry.io` и `o1.ingest.sentry.io` получают DNS `REFUSED` (rcode 5), в логах подтверждена блокировка `https://play.googleapis.com/log` |
| Вход по ссылке и коду, сохранение токена в файле между запусками, ручное отключение телеметрии | PASS (с оговоркой) | Реальный вход в `agy` выполнен (2026-12-13): `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1`, `AGY_CLI_DISABLE_AUTO_UPDATE=true`, токен сохранён в `/home/claude/.gemini/antigravity-cli/antigravity-oauth-token` (`0600`) в home volume профиля и сохраняется между запусками; ручное отключение телеметрии через `/config` ещё не подтверждено |
| Установка официальным `install.sh` | SKIP | Скрипт не умеет фиксировать версию; образ ставит тот же архив релиза, зафиксированный URL и SHA-512 |

### Отложено: нужен реальный аккаунт или другой хост

Эти проверки не выполнены и не должны потеряться; пока они не пройдены, #2 остаётся открытым.

- Ручное отключение телеметрии Antigravity CLI через `/config` (реальный вход и сохранение токена в файле уже проверены).
- Реальный вход в Claude Code (один реальный аккаунт + второй профиль без входа для проверки разных `device_id` и `hostname`, при наличии второго SOCKS5 — разные выходные IP), сохранение авторизации после переименования.
- Запросы Claude Code после входа: наблюдать, в какие домены он ходит, и подтвердить, что список `BLOCKED_DOMAINS` покрывает телеметрию текущей версии (в документации названы только хосты Datadog; Statsig и Sentry взяты из старой версии документации).

## Ручная проверка #3 с реальной подпиской (#12) — 2026-12-13

Использованы временные профили, отдельные проекты Compose, тома и теги образов. Вход в аккаунт агента не выполнялся.

| Этап | Результат | Наблюдение |
|---|---|---|
| Первый выходной прокси напрямую | FAIL | `--check` принял конфигурацию, проверка SOCKS5 не прошла, DNS и страна пропущены. Шлюз не стал готов к запуску агента. Причина отказа не установлена. |
| Второй выходной прокси напрямую | PASS | SOCKS5 и DNS прошли. При ожидаемой US проверка страны завершилась ошибкой, запуск заблокирован. Отдельный HTTPS-запрос из шлюза показал DE. С ожидаемой DE в тестовом профиле все применимые этапы `--check` прошли, код 0. |
| Запуск напрямую и повтор без обновления подписки | PASS | Оба вызова `ai-box --verbose ПРОФИЛЬ --version` пропустили сборку, Antigravity CLI вывел версию и завершился с кодом 0. |
| Импорт и промежуточный прокси | PASS | Выбран узел VLESS с TLS из реальной подписки. В `--check` прошли конфигурация и промежуточный узел. Отдельный HTTPS-запрос через этот узел во временном шлюзе прошёл проверку сертификата. |
| Диагностика с тестовой заменой выхода | PASS | Вместо SOCKS5 задан публичный HTTPS-сервис с фиктивными реквизитами. Как ожидалось, этап SOCKS5 завершился ошибкой, DNS и страна пропущены, код 1. |
| Полная цепочка с реальным выходным прокси | NOT RUN | Нет разрешения передавать реквизиты выхода через промежуточный узел. Осталось проверить SOCKS5, DNS, страну, запуск агента и повтор без сборки по этому маршруту. |

## Приёмка #13 — UX, интеграция с Orca, единые монтирования и ускорение сборки — 2026-12-13

Проверено на ветке `integration/spec-3` в среде WSL2 / Docker Engine без раскрытия реальных IP-адресов, содержимого буфера обмена и реквизитов прокси.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Синтаксис и линтер | PASS | `py_compile`, `bash -n` и `shellcheck -S warning` по `entrypoint.sh`, `agent-entrypoint.sh`, `ensure-locale.sh` и `tests/*.sh`: 0 ошибок и 0 предупреждений |
| Контрактные и модульные тесты | PASS | На хосте прошли `tests/check.py` (12), `tests/integrations.py` (4), `tests/proxies.py` (15) и `tests/launcher.py` (77): выбор **профиля**, заголовок tmux, `--shell`, `--default`, обёртки `ai-box-agy`/`ai-box-claude`, `MOUNTS`, `--progress=quiet`, точечная пересборка, проброс X11-сокета и файл часового пояса `/etc/timezone` |
| Сборка `ai-box-agent` и `tests/installed.sh` | PASS | `DOCKER_BUILDKIT=1 docker build -f Dockerfile.agent -t ai-box-agent .`; в контейнере без сети `tests/installed.sh` подтвердил пользователя `agent`, `/home/agent`, отсутствие `locales-all`/`tesseract`/`java`, наличие `xclip`, закреплённые версии ClawGod/Claude, Antigravity CLI и RTK, генерацию `nl_NL.UTF-8` через `LOCPATH` и `go run` |
| Инкрементальный кэш BuildKit | PASS | Во временной копии контекста сборки добавлен комментарий в конец `agent-entrypoint.sh`: слой `apt-get`, перенос базовых инструментов и слои загрузки `claude`/`agy`/`rtk` взяты из кэша (`CACHED`), пересобраны только `COPY agent-entrypoint.sh`, `WORKDIR` и экспорт образа |
| Сетевые и Docker-проверки `ai-box-vpn-gateway` | PASS | `tests/tun.sh` в read-only контейнере подтвердил запуск официального бинарника `mihomo` со стеком `gvisor` TUN от UID 65532 и локаль `nl_NL.UTF-8` через `LOCPATH`; на Omarchy 2026-12-15 повторно прошли `tests/mihomo.py`, `tests/refresh.py`, `tests/ports.py` (9/9), `tests/diagnostics.py` и все пять проверок образа шлюза. `tests/tun.sh` проверяет также маршрут к внешнему прокси через Docker по `eth0` |
| Проброс буфера обмена X11/WSLg (`xclip`) | PASS | `tests/launcher.py` проверил проброс сокета `/tmp/.X11-unix/X*` и `DISPLAY`/`XAUTHORITY` и игнорирование удалённого/отсутствующего `DISPLAY`; в реальном контейнере `ai-box-agent` с проброшенным `/tmp/.X11-unix/X0` и `DISPLAY=:0` команда `xclip -selection clipboard -o -t TARGETS` подключилась к дисплею WSLg без чтения данных буфера |
| Часовой пояс в контейнерах (`/etc/localtime`, `/etc/timezone`, `TZ=UTC`) | PASS | `/etc/localtime` переведён из симлинка в обычный файл в обоих образах, `/etc/timezone` для `agent` монтируется как `:ro` из временного файла лаунчера с `${TZ}\n` (`rm -f /etc/timezone` в read-only шлюзе); в пересобранных `ai-box-agent` (`Europe/Berlin`) и `ai-box-vpn-gateway` (`America/New_York`) `date`, `env -u TZ date` и Node `Intl.DateTimeFormat` используют профиль, а `TZ=UTC`/`TZ=Etc/UTC` остаются настоящим UTC |
| Живая приёмка Windows Orca (`ai-box-agy`, терминал) | PASS | При настройке в Orca `Command: ai-box-agy` и `Arguments: --dangerously-skip-permissions` терминальный режим Orca запустил контейнер профиля `agy1` (`["agy","--dangerously-skip-permissions"]`); проверка `cloudflare.com/cdn-cgi/trace` подтвердила выход через **выходной прокси** (`US`), отличный от маршрута хоста (`DE`) |
| Windows Orca: Antigravity Native Chat, модели и Usage Gauge | OUT OF SCOPE | В встроенном чате (Native Chat) отображается только `Hydrogen` и запрос входа: по коду демона Orca (`orcad-server.js`) чат, обнаружение моделей и индикатор квот задают `ignoreAgentCommandSetting: true` и вызывают хостовый `agy` с проверкой `~/.gemini/antigravity-cli/antigravity-oauth-token`. Копирование токенов и **состояния агента** на хост противоречит ADR 0002; ограничение зафиксировано в [docs/agents-and-tools.md](docs/agents-and-tools.md) |
| Windows Orca: Claude Code (`ai-box-claude`) | PASS | Пользователь подтвердил живую работу профиля `cc1` (`AGENT=claude`) как в обычном терминале, так и в Windows Orca в обоих режимах (Terminal и Native Chat); обёртка `ai-box-claude` и `--default claude` проверены в `tests/launcher.py`. Индикатор квот Orca читает хостовый `~/.claude` напрямую и остаётся вне объёма по ADR 0002 |

## Orca: пути через мост и Linux-хост — 2026-12-15

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Пути и файлы Windows Orca из профиля (ADR 0005) | PASS | Живая проверка в WSL: путь скриншота (`tab screenshot`, текст и `--json`) заменён на `/run/ai-box-host/files/…png`, файл читается; скриншот `computer get-app-state` скопирован; `tab list --environment "archlinux (WSL)" --worktree path:/home/user/dev/claude-box` работает; `upload --files /tmp/x.png` отклонён с понятным сообщением |
| Поиск CLI Orca на Linux (`orca-ide`) | PASS | `tests/integrations.py`: `orca` из `PATH` (экранный диктор) не берётся, находится `~/.local/bin/orca-ide`, затем `orca-ide` из `PATH`, `AI_BOX_ORCA` важнее всего; ответ поддельного Linux-CLI через мост переведён без формата Windows |
| Живая приёмка Orca на Linux-хосте (Omarchy, Hyprland) | PASS | На хосте `~/.local/bin/orca-ide` ведёт в `~/.cache/orca/appimage/launcher/orca-ide`. Хост и контейнер `agy1` через `status --json` видят один runtime 1.4.309. Работает `tab list --worktree path:/home/user/dev/ai-box`. Для `upload --files /tmp/x.png` мост вернул `is not in a mounted directory` |
| Скриншоты браузера из профиля | PASS | В 1.4.309 команда — `orca screenshot --page <id>`. На example.com текст и `--json` вернули пути в `/run/ai-box-host/files/`, оба PNG декодированы (903×583). Проверены обычная вкладка и `--headless`. На `about:blank` Orca вернула тайм-аут отрисовки даже напрямую на хосте |
| Computer Use под Hyprland 0.57.2 | PASS | Из `cc1` мост нашёл отдельное GTK-окно по PID, показал его ID и вернул читаемый PNG 600×324. Без фокуса ввод отклонён. С `--restore-window` тестовое поле зарегистрировало ровно один клик и строку `hello Linux` из `--text-stdin`. Сама Orca 1.4.309 для этого окна вернула `app_not_found`. 2026-12-15, Orca 1.4.310, сеанс в foot: `list-apps`, `list-windows`, `set-value`, `type-text --element-index` и клик по элементу в окне zenity через AT-SPI прошли в фоне с проверкой результата. Ввод через `wtype` при фокусе на терминале пользователя был отклонён. Найдено и исправлено: для окон Orca и Brave на неактивных рабочих столах мост снимал область активного стола, то есть терминал; теперь возвращает `Window is not on screen` и `isOffscreen: true`. С `hypr-`-ID флаги `--max-elements`, `--query` и подобные больше не уводят вызов в Orca с ошибкой `Invalid numeric value for --window-id`. С `--restore-window` текст через `wtype` дошёл, а клик по координатам давал только нажатие: GTK 4 получал отпускание лишь со следующим движением указателя, и следующий клик смешивался с предыдущим. После исправления (сдвиг курсора на 1 px после клика) тестовое GTK 4-окно получало нажатие и отпускание сразу в указанной точке, а zenity закрылся по клику на OK с введённым текстом. Ctrl+V в Claude Code из `cc1` через foot и tmux 3.8 (`extended-keys=always`, `csi-u`) вставил PNG из буфера Wayland. 2026-12-15, из чата Orca 1.4.310 (Claude Code в контейнере, вызовы через мост): `capabilities`, `list-apps` и `list-windows` работают, Brave и foot на скрытых столах помечены `isOffscreen: true`, `get-app-state` для них со снимком возвращает `Window is not on screen`, снимок окна Orca показывает сам чат. Для Orca и Brave дерево пустое (Orca отвечает `app_not_found`), `--query` и `--max-elements` с `hypr-`-ID проходят без ошибок. В окне zenity на скрытом столе `set-value` и `type-text --element-index` прошли в фоне со статусом `verified`, клик по OK через AT-SPI закрыл окно с введённым текстом. С `--restore-window` клик по полю, ввод через `wtype` и клик по OK сработали сразу, после закрытия zenity фокус вернулся в Orca. Ввод без флага в окно не в фокусе отклонён. Картинка, вставленная Ctrl+V в чат Orca, дошла до Claude Code в контейнере. `tests/integrations.py`: 17 тестов OK |
| Установка навыков в контейнере | PASS | В `agy1` скрипт `/home/user/dev/ai/install.sh` с временным `HOME` установил 9 навыков. Проверены ссылки Claude Code на `orca-cli` и `orchestration` |
| Буфер Claude Code 2.1.337 в Omarchy | PASS | В `cc1` выделение 12 символов событиями мыши через tmux прочитано на хосте через `wl-paste`. В обратную сторону проверены кириллица через `xclip`, побайтовое совпадение PNG и вставка Ctrl+V в Claude Code (`[Image #1]`). Исходное содержимое буфера восстановлено |

## Windows (WSL2) после моста Hyprland — 2026-12-15

Claude Code (`ai-box-claude`, профиль `cc1`) в чате Windows Orca 1.4.308, ai-box `caaf349`, хост `6.18.58.1-microsoft-standard-WSL2`. В образе `xclip` ведёт в `host-bridge.py`.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Сеть профиля | PASS | `cdn-cgi/trace` показал страну выхода `DE` |
| Orca CLI и скриншот вкладки | PASS | `status --json`: runtime `ready`. Вкладка example.com, созданная `tab create --headless --worktree id:…` в Windows-worktree, и `screenshot --page <id> --json` вернули путь `/run/ai-box-host/files/…png`, PNG читается. Проект `claude-box` открыт в Orca через WSL-рантайм (`--environment wsl:archlinux`). Без `--environment` `tab create` отвечает «This workspace runs on a paired server», а с ним `browser_unavailable`: в WSL-рантайме Orca нет браузера, поэтому вкладки создаются только в Windows-worktree |
| Computer Use на Windows | PASS | `capabilities`: `win32`, `orca-computer-use-windows`. `list-apps`, `list-windows` и `get-app-state --query/--max-elements` без `hypr`-ID и ошибок `hyprctl`. Скриншот окна пришёл из `/run/ai-box-host/files/`. `launch-app notepad` с первого раза упал с ошибкой WSL interop `UtilAcceptVsock … accept4 failed 110`, повтор прошёл (`delivery: background`). Клик «Add New Tab» вывел Блокнот вперёд (`foreground`). `type-text --element-index` в пустую вкладку дал `verified` в фоне. `type-text` без индекса, пока Блокнот был впереди, прошёл синтетическим вводом. `hotkey` при неактивном окне отклонён с `background_unavailable`. Тестовая вкладка закрыта через File → Close tab → Don't save, остальные вкладки не тронуты. `--restore-window` не использовался |
| Буфер и картинки | PASS | `/run/ai-box-host/wayland-clipboard` нет. `xclip -selection clipboard -o -t TARGETS` подключился к WSLg (`DISPLAY=:0`) и вернул список форматов, содержимое не читалось. Картинки, вставленные Ctrl+V в чат Orca, дошли до Claude Code |
| Слияние Claude settings в `install.sh` (`~/dev/ai` `4464018`) | PASS | После `install.sh` в `~/.claude/settings.json` есть `statusLine`, хук `rtk hook claude` и все 7 правил deny из `claude/settings.json`. Повторный запуск без `differs` |

Осторожно: `get-app-state --query` ищет и по тексту документов. В приложениях с открытыми файлами пользователя (например, в Блокноте с восстановленными вкладками) запрос по короткому слову выводит содержимое документа. Отфильтровывайте строки `document` или выбирайте слово запроса, которого нет в тексте.

## Windows (WSL2) после моста Hyprland, обычный терминал — 2026-12-15

Claude Code 2.1.337 (`ai-box-claude`, профиль `cc1`) в Windows Terminal, ai-box `464f662`, `~/dev/ai` `140a3bf`, Docker Engine 29.10.1, хост `6.18.58.1-microsoft-standard-WSL2`. В образе `readlink -f /usr/local/bin/xclip` ведёт в `/usr/local/lib/ai-box/host-bridge.py`.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Тесты на хосте | PASS | `check.py` (12), `integrations.py` (17), `launcher.py` (83), `proxies.py` (15), `ports.py` (9): OK. `mihomo.py`: PASS (direct, shared SOCKS5 и HTTP, разные выходы, fail-closed HTTP и DNS). `diagnostics.py` завершился с кодом 0. `bash -n` для скриптов без ошибок |
| `tests/tun.sh` в образе шлюза (`267e661`) | PASS | «gateway starts, unprivileged Mihomo receives the TUN fd, protected route uses TUN, IPv6 disabled, custom locale active» |
| Сеть профиля | PASS | `ai-box --check cc1`: Configuration, SOCKS5, DNS, Country ok. `cdn-cgi/trace` из контейнера: `loc=DE` |
| `xclip` через `host-bridge.py` без маркера Wayland | PASS | `/run/ai-box-host/wayland-clipboard` нет. Строка с кириллицей записана `xclip -selection clipboard` и прочитана через `-o` без искажений. `-o -t TARGETS`: `TARGETS UTF8_STRING`. Исходный буфер сохранён, восстановлен и сверен побайтно |
| Картинка из Windows → Ctrl+V в Claude Code | FAIL → исправлено, PASS | Claude Code в «WSL» читает картинку через `powershell.exe` (`Clipboard::GetImage()` → base64 PNG), а `powershell-clipboard.sh` отклонял этот вызов, поэтому Claude Code отвечал «no image in clipboard». Обойти через `xclip` нельзя: картинку в буфере Windows (`ContainsImage()` = True) WSLg в X11 не передаёт, `TARGETS` содержит только текстовые форматы. Исправление: фильтр передаёт вызов в мост (`clipboard image`, фиксированный скрипт Windows PowerShell с `-Sta`). На хосте скрипт вернул PNG 64×48, без картинки завершается с кодом 1. Текстовые `set`/`get` с `-Sta` работают. После перезапуска `cc1` картинка, скопированная из браузера, вставлена Ctrl+Alt+V (Windows Terminal шлёт `\u0016`) в Claude Code как `[Image #1]` |
| Выделение мышью → Windows | PASS | Пользователь выделил текст в Claude Code и вставил его в Windows-приложение |
| Orca CLI из терминала | PASS | `status --json`: runtime `ready`, Orca 1.4.308. `computer capabilities`: `win32`, `orca-computer-use-windows`. `list-apps` вернул Windows-процессы. Ошибок `hyprland`/`hyprctl` нет |
| Слияние Claude settings в `install.sh` | PASS | Первый запуск: `merged … (from …/claude/settings.json)`, повторный: `ok … (merged from repo)`, предупреждения `differs` нет. В файле есть `statusLine`, хук `rtk hook claude` и 7 правил deny. `tests/test_install.py`: 15 тестов, OK. Слияние заменило `model`, выбранную через `/model` (`opus`), на значение из репозитория (`sonnet`). Так задумано |
| Statusline | PASS | Пользователь видит statusline в сеансе Claude Code |
| `~/.claude/CLAUDE.md` без `~/Shared` | PASS | `grep -c Shared` → 0 |

## Системные пакеты и браузерные тесты без root — 2026-12-20

| Проверка | Результат | Доказательство |
|---|---|---|
| Сборка образа с зависимостями Chromium | PASS | `DOCKER_BUILDKIT=1 docker build -f Dockerfile.agent -t ai-box-agent:pw-check .` (код 0); слой `playwright@1.64.1 install-deps chromium` |
| `tests/installed.sh` с проверкой библиотек Chromium | PASS | В контейнере без сети, включая `libatk-1.0`, `libatk-bridge-2.0`, `libatspi`, `libXcomposite`, `libXdamage`, `libgbm`, `libnss3`, `libasound`, `libxkbcommon` |
| `npm run smoke` реального проекта (Playwright 1.64.1, chromium-headless-shell v1248) от пользователя `agent` | PASS | Контейнер без сети, браузер скопирован из `~/.cache/ms-playwright`: 7/7. В старом образе те же тесты падали на `libatk-1.0.so.0` |
| `tests/apt.py` (6) и `tests/launcher.py` (83) | PASS | Имена пакетов проверяются до вызова Docker; `docker exec --privileged -u root` в свой контейнер (id из `/proc/self/mountinfo`); запись только после успеха, без дублей; `sudo` пропускает только `apt/apt-get install` |
| Установка в живом контейнере | PASS | Образ `ai-box-agent:pw-check`, `--cap-drop ALL`, `no-new-privileges`, UID 1000: `sudo apt-get install -y cowsay` поставил пакет и записал его в список; `ai-box-apt install no-such-pkg-xyz` упал и ничего не записал |
| Пакет из списка попадает в образ | PASS | Временная копия контекста с `cowsay` в `packages/apt.txt`: пересобран только последний слой, `cowsay` работает в образе без сети; `build_key` лаунчера меняется при изменении списка |

## Повторение офлайн сетевых проверок

Не запускайте `resolve.sh` сразу после `firewall.sh`: Docker повторно выдаёт тот же адрес, и запоздалый ответ `1.1.1.1` на положительный контроль предыдущего контейнера порождает одиночный RST, который `resolve.sh` честно считает пакетом (воспроизведено; отдельно или после другого теста проходит).

Команда `python3 tests/ports.py` пересобирает образ `ai-box-vpn-gateway` и проверяет автопроброс на реальный хост, доступ к служебному порту и ограничения `HOST_PORTS`. Для доступа к сервисам реального хоста проверьте также [его файрвол](docs/host-access.md).

```bash
docker build -f Dockerfile.gateway -t ai-box-vpn-gateway .
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/resolve.sh:/test:ro" ai-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/firewall.sh:/test:ro" ai-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --entrypoint bash \
  -v "$PWD/tests/country.sh:/test:ro" ai-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --entrypoint bash \
  -v "$PWD/tests/blocked.sh:/test:ro" ai-box-vpn-gateway /test
docker run --rm --read-only --cap-drop ALL --cap-add NET_ADMIN --cap-add MKNOD \
  --cap-add SETUID --cap-add SETGID --cap-add SETPCAP --cap-add CHOWN \
  --cap-add NET_BIND_SERVICE --cap-add KILL --device-cgroup-rule 'c 10:200 rwm' \
  --security-opt no-new-privileges --tmpfs /run --tmpfs /tmp \
  --sysctl net.ipv6.conf.all.disable_ipv6=1 \
  --sysctl net.ipv6.conf.default.disable_ipv6=1 \
  --sysctl net.ipv4.ip_unprivileged_port_start=1024 \
  --entrypoint bash -v "$PWD/tests/tun.sh:/test:ro" ai-box-vpn-gateway /test
```

Country test использует только фиктивные ответы curl и проверяет реальный nft set, совпадение/несовпадение/восстановление и kernel expiry. Он не подтверждает геолокацию провайдера. NET_RAW выдаётся только тестовому tcpdump, не рабочим сервисам.

Для реальной сетевой приёмки нужен активный metadata-only capture на eth0 с проверенным положительным контролем (пакет наблюдаемого разрешённого подключения виден). Не сохраняйте SOCKS payload/пароли. Для каждого сценария из #1 фиксируйте отдельный PASS/FAIL/SKIP/NOT RUN. Недоступность проверки не означает успешную блокировку.
