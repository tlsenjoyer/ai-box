# Приёмка обновлённой #1 — 2026-12-09

Среда: WSL2, Docker Engine 29.10.1; на хосте `/dev/net/tun` отсутствует, gateway создаёт узел только внутри контейнера. Реальные SOCKS5-реквизиты и пользовательский OAuth не использовались. Внешняя приёмка пока не завершена.

| Сценарий | Результат | Доказательство / ограничение |
|---|---|---|
| Python и shell syntax | PASS | `py_compile` по Python-файлам и `bash -n` по entrypoints и shell tests; ShellCheck не установлен на этом хосте — NOT RUN |
| Контракты конфигурации/environment | PASS | `tests/check.py`: URI, шлюз не разрешает имя, country validation, очистка environment (launcher — `tests/launcher.py`) |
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
| Dev server: прежний механизм `DEV_PORTS` | SKIP | Заменён автопробросом (#2), см. таблицу «Приёмка #2» |
| Mounts/владелец файлов/SSH cache/состояние после рестарта | PASS | `/tmp/claude-box-files-acceptance.log`: файлы проектов и `~/dev`, SSH fixture/cache, home/mise volumes и владельцы UID/GID 1000:1000; host Claude/gh auth не смонтированы. Отдельный новый mise volume подтвердил запись непривилегированным UID и сохранение после пересоздания |
| OAuth/gh/device ID / реальное отсутствие телеметрии | NOT RUN | Требуются действия владельца аккаунтов и сеть |
| Реальное продолжение прежней сессии из Orca | NOT RUN | Метаданные исходных JSONL 2.1.202 изучены без публикации разговоров; реальное продолжение требует OAuth и проверки целевой версии |
| MCP, в том числе Remnawave | NOT RUN | Отдельный MCP endpoint/команда и реквизиты не предоставлены |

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
| Реальное подключение существующих volumes `claude-box_*` через `COMPOSE_PROJECT=claude-box` | NOT RUN | Старых volumes на этом хосте нет |
| Сохранение авторизации и сессий после переименования | NOT RUN | Нужны реальный аккаунт и прежние volumes |
| Автопроброс: сервер на loopback и на всех интерфейсах появляется на `127.0.0.1` хоста и снимается после остановки | PASS | `tests/ports.py` (реальный Docker, настоящий образ шлюза); слушатель хоста только на `127.0.0.1` |
| Автопроброс: потоковая передача 1 МиБ, push от сервера, half-close (как WebSocket/HMR) | PASS | `tests/ports.py` |
| Занятый порт хоста ожидает и пробрасывается автоматически после освобождения | PASS | `tests/ports.py` |
| Служебные порты (DNS шлюза, служебный порт проброса) не пробрасываются | PASS | `tests/ports.py`: оба порта реально слушают в шлюзе, в состоянии моста их нет |
| Первый занявший порт хоста профиль сохраняет его, второй ждёт и берёт после освобождения | PASS | `tests/ports.py` (два шлюза, два моста) |
| Служебный процесс проброса отказывает на служебные порты | PASS | `tests/ports.py` |
| Служебный порт проброса доступен только с адреса хоста на bridge | PASS | `tests/ports.py`: хост подключается (положительный контроль), соседний контейнер — нет; однократная ручная проверка: убрать `ip saddr $router` из правила — тест падает (в репозитории не автоматизировано) |
| Порты хоста закрыты по умолчанию и открыты только перечисленные в `HOST_PORTS` | PASS | `tests/ports.py` |
| Состояние моста удаляется при остановке; `ai-box --ports`: активные, ожидающие, устаревшее состояние, ошибка моста | PASS | `tests/ports.py`, `tests/launcher.py` |
| `DEV_PORTS` отклоняется с указанием замены; `HOST_PORTS` проверяется и передаётся шлюзу; launcher не добавляет публикацию портов в Compose | PASS | `tests/launcher.py`, `tests/check.py` (разбор `HOST_PORTS`); в `docker-compose.yml` нет `ports:` |
| Доступность проброса из LAN-машины | NOT RUN | LAN-машина не использовалась; проверено только, что слушатель хоста привязан к `127.0.0.1` |
| Проброс на Windows `localhost` из браузера Windows/Orca | NOT RUN | Нужен Windows-хост; на WSL2 это штатный localhost forwarding |
| Блокировка доменов: домен и поддомены получают REFUSED, другие имена и «соседний» домен — нет, пустой список ничего не блокирует | PASS | `tests/blocked.sh` в образе шлюза (настоящий Unbound) |
| `BLOCKED_DOMAINS`: проверка значения (без внедрения конфигурации Unbound), умолчание для `agy` и для Claude Code (`datadoghq.com,browser-intake-us5-datadoghq.com,sentry.io,statsig.anthropic.com`), явный пустой отключает, видно в шаблоне | PASS | `tests/check.py`, `tests/launcher.py`; действие самого отказа проверено отдельной строкой выше |
| Профиль `agy` запускает `agy` и передаёт ему аргументы; импорт сессий для него отклоняется с ошибкой | PASS | `tests/launcher.py` (поддельный `docker`) |
| У Antigravity CLI те же доступы к проектам, SSH, Docker и Orca, что у Claude Code: окружение запуска | PASS | Реальный `launch()` с двумя временными профилями (`agy` и Claude Code) и одним набором проверок внутри контейнера: тот же пользователь, запись и `git commit` в каталоге проекта, `docker version` через сокет, читаемый `~/.ssh/config`, `host-connect` на месте, вывод совпал. Различались только hostname профилей и отказ DNS для `play.googleapis.com`/`o1.ingest.sentry.io` у `agy` (то, что и должно различаться). Orca в этой проверке не отвечала (`Host integration failed`) у обоих: на этом Linux-хосте нет Windows Orca; SSH-агент в контейнер не пробрасывается у обоих |
| Реальный сеанс `agy`, в котором агент сам пользуется SSH, Docker и Orca | NOT RUN | Нужен вход в аккаунт Google; см. «Отложено» |
| `ai-box ПРОФИЛЬ --version` с профилем `agy` через настоящий launcher (шлюз, прокси из `.env`, общий netns) | PASS | Напечатана `1.5.28`, код возврата 0; временные профили, контейнеры и тома удалены |
| Antigravity CLI 1.5.28: архив релиза совпал с SHA-512 из официального манифеста, бинарник запускается (`--version`), без входа обращается к `play.googleapis.com` | PASS | Разовая проверка вне репозитория: архив распакован в отдельный каталог и запущен в Docker-сети без выхода наружу с журналом DNS. Имена `AGY_CLI_DISABLE_AUTO_UPDATE` и `AGY_CLI_FORCE_FILE_TOKEN_STORAGE` найдены в бинарнике; значения взяты из официальной страницы поиска неисправностей и отчётов сторонних проектов |
| Блок установки Antigravity CLI из `Dockerfile.agent` в урезанном образе (проверки выполнены от непривилегированного пользователя, сборка — от root): SHA-512 проверен при сборке, `agy --version` равна закреплённой, бинарник в `/opt/agy` вне home и недоступен на запись, автообновление выключено, файловое хранение токена включено; неверная контрольная сумма ломает сборку | PASS | Разовая проверка: блок и проверки из `tests/installed.sh` взяты из репозитория и выполнены в образе `debian:bookworm-slim` |
| Полная сборка образа агента и весь `tests/installed.sh` (команды, Claude/ClawGod, Java, Go, Antigravity CLI) | PASS | `docker build -f Dockerfile.agent -t ai-box-agent .` (код 0), затем `tests/installed.sh` в образе без сети: `PASS: required commands, standard ClawGod/native Claude, pinned Antigravity CLI outside home, UTF-8, nonroot Java/Go` |
| Адрес приёма ошибок Sentry | PASS (с оговоркой) | Хост, с которым `agy` обращается к Sentry, не наблюдался: в бинарнике нет статического DSN, до входа обращений нет. Облачный адрес приёма всегда имеет вид `oNNN.ingest.sentry.io`, а блокируется вся зона `sentry.io`: `tests/blocked.sh` проверяет отказ для `o1.ingest.sentry.io`, а настоящий launcher подтвердил его в контейнере `agy`. Блокировка не покроет Sentry на другом домене (собственный или проксирующий адрес); это можно выяснить только наблюдением после входа (см. «Отложено») |
| Вход по ссылке и коду, сохранение токена в файле между запусками, ручное отключение телеметрии | NOT RUN | Нужен реальный аккаунт Google; в разовой проверке без входа CLI напечатал ссылку авторизации и предложил вставить код, дальше проверка не шла |
| Установка официальным `install.sh` | SKIP | Скрипт не умеет фиксировать версию; образ ставит тот же архив релиза, зафиксированный URL и SHA-512 |

### Отложено: нужен реальный аккаунт или другой хост

Эти проверки не выполнены и не должны потеряться; пока они не пройдены, #2 остаётся открытым.

- Реальный вход в Antigravity CLI (ссылка и вставленный код) и сохранение токена в файле между запусками (`AGY_CLI_FORCE_FILE_TOKEN_STORAGE`), ручное отключение телеметрии через `/config`. Нужен аккаунт Google.
- Реальный сеанс `agy`, в котором агент сам использует SSH, Docker и Orca. Нужен аккаунт Google; окружение запуска уже сверено с Claude Code.
- Реальный вход в Claude Code в двух профилях: разные `device_id` и hostname, выход через разные SOCKS5, сохранение авторизации после переименования. Нужны аккаунты.
- Запросы Claude Code после входа: наблюдать, в какие домены он ходит, и подтвердить, что список `BLOCKED_DOMAINS` покрывает телеметрию текущей версии (в документации названы только хосты Datadog; Statsig и Sentry взяты из старой версии документации).
- Запросы `agy` после входа: наблюдать, в какие домены он ходит, и подтвердить хост Sentry и список `BLOCKED_DOMAINS` (захват только метаданных на eth0 с положительным контролем).
- Реальные тома `claude-box_*` через `COMPOSE_PROJECT=claude-box` и сохранение сессий. Нужен хост со старыми томами.
- Доступность проброса из Windows `localhost` и из LAN. Нужен Windows-хост и другая машина.
- Реальный поиск SOCKS5/DoH: имя прокси из профиля на хосте, где оно разрешается.
- Orca из контейнера с реальной Windows Orca и её отказ постороннему контейнеру.
- ShellCheck для скриптов (не установлен на этом хосте).

## Повторение офлайн сетевых проверок

Не запускайте `resolve.sh` сразу после `firewall.sh`: Docker повторно выдаёт тот же адрес, и запоздалый ответ `1.1.1.1` на положительный контроль предыдущего контейнера порождает одиночный RST, который `resolve.sh` честно считает пакетом (воспроизведено; отдельно или после другого теста проходит).

Проверки шлюза для проброса (служебный порт только для хоста, порты хоста закрыты по умолчанию) выполняет `python3 tests/ports.py` в настоящем контейнере шлюза, а не в offline-скриптах образа. Автопроброс и доступ к хосту проверяет `python3 tests/ports.py` (реальный Docker, образ `ai-box-vpn-gateway` пересобирается тестом).

```bash
docker build -f Dockerfile.gateway -t ai-box-vpn-gateway .
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/firewall.sh:/test:ro" ai-box-vpn-gateway /test
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/resolve.sh:/test:ro" ai-box-vpn-gateway /test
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
