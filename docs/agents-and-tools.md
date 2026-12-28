# Агенты и инструменты в контейнере

## Claude Code

В образе стоит официальный Claude Code и [ClawGod](https://github.com/0Chencc/clawgod). ClawGod не гарантирует анонимность и не скрывает от модели содержимое проектов. Claude Code обновляется пересборкой образа.

В контейнере (пользователь `agent`, домашний том `agent-home`) есть Docker CLI, Go, Node, npm, pnpm и `mise`. Java и другие рантаймы ставятся через `mise` по требованию проекта:

```bash
mise use java@temurin-21
./gradlew test
```

Агент коммитит от имени и email из вашего `git config` на хосте. Чтобы войти в GitHub отдельным аккаунтом, откройте shell контейнера (`ai-box --shell ИМЯ`) и выполните `gh auth login --with-token`, передав токен через stdin.

**Буфер обмена Wayland.** Если на Linux-хосте заданы `WAYLAND_DISPLAY` и доступны `wl-copy` и `wl-paste` (пакет `wl-clipboard`), запустите новый сеанс `ai-box`. Выделите текст мышью в Claude Code и вставьте его в приложение хоста. В обратную сторону поддерживаются текст и PNG (Ctrl+V в Claude Code). Профиль может читать общий буфер хоста. Мост обрабатывает запросы Claude Code к `xclip -selection clipboard`, остальные вызовы, включая `PRIMARY`, выполняет системный `xclip`. Сокет Wayland в контейнер не передаётся.

**Буфер обмена Claude Code в WSL.** Ядро WSL2 называется `…-microsoft-standard-WSL2`, поэтому Claude Code в контейнере считает, что работает в WSL, и работает с буфером через `powershell.exe`: копирует выделенный текст и читает картинку при Ctrl+V (`Clipboard::GetImage()`, PNG в base64). В образе вместо него лежит `powershell-clipboard.sh`: он пропускает только эти три вызова Claude Code (`Set-Clipboard`, `Get-Clipboard -Raw` и `GetImage()`), а на всё остальное отвечает, что PowerShell недоступен. Эти вызовы через мост хоста (`host-bridge.py`, инструмент `clipboard`) выполняет Windows PowerShell хоста с фиксированными скриптами. Только так скопированное попадает в журнал буфера обмена Windows (Win+V): текст, пришедший через синхронизацию буфера X11/WSLg, в журнал не записывается. А картинки WSLg в X11 не передаёт вовсе, поэтому без моста Ctrl+V отвечает «no image in clipboard». Если мост недоступен, используется `xclip` на проброшенном X11/WSLg (см. «Antigravity CLI» ниже). Если после обновления Claude Code копирование или вставка картинок снова пропали, сверьте строки скриптов в `tests/integrations.py` с новой версией.

**Цвета терминала.** При интерактивном запуске `ai-box` передаёт в контейнер `TERM`, `COLORTERM`, `TERM_PROGRAM`, `TERM_PROGRAM_VERSION`, `WT_SESSION` и `VTE_VERSION` хоста. Без них Docker ставит `TERM=xterm`, агенты переходят на 16 цветов, и, например, маскот Claude Code становится базовым зелёным цветом терминала. Если для `TERM` хоста в образе нет terminfo, entrypoint заменяет его на `xterm-256color`.

## Скиллы хоста и Omarchy

Если на хосте есть `~/.agents/skills`, `ai-box` подключает этот каталог только для чтения в `/run/ai-box-skills/host`, даже при пустом `MOUNTS`. При каждом запуске entrypoint добавляет ссылки на все доступные скиллы (с читаемым `SKILL.md`) в `~/.agents/skills` и `~/.claude/skills` профиля и удаляет устаревшие ссылки, созданные им ранее. Битые ссылки на хостовые пути (не подключённые в контейнер) пропускаются, а скиллы, уже установленные в самом профиле под тем же именем, не перезаписываются. Так все профили Claude Code и Antigravity CLI получают один и тот же набор скиллов с хоста.

Если на хосте есть `/usr/share/omarchy/default/agents/skills/omarchy`, `ai-box` отдельно подключает этот каталог только для чтения в `/run/ai-box-skills/omarchy`, и entrypoint связывает его как `omarchy` в `~/.agents/skills` и `~/.claude/skills` профиля (с приоритетом над битой ссылкой из `~/.agents/skills` хоста). Он обновляется вместе с Omarchy. Свой скилл с именем `omarchy` entrypoint не трогает. Скилл описывает хост, а не контейнер: команды из него агент выполняет через `ssh ai-box-host`.

## Системные пакеты

Агент работает без root и `sudo`, а программы в домашней папке (`mise`, `npm`, `uv`, `go install`) ставит сам. Пакет Debian ставится командой `ai-box-apt install ПАКЕТ...` в контейнере. Агентам знать её не нужно: `sudo` в образе подменён, и `sudo apt-get install ПАКЕТ` (или `sudo apt install`) делает то же самое, а любую другую команду `sudo` отклоняет с подсказкой.

- Пакет сразу ставится в текущий контейнер через `docker exec --privileged -u root` в свой же контейнер. Доступ к Docker у агента и так равен root на хосте, поэтому новых прав это не даёт.
- После успешной установки пакет дописывается в `packages/apt.txt` этого репозитория. Неудачная установка ничего не записывает, так что опечатка не сломает сборку. При следующем запуске `ai-box` видит изменение списка и пересобирает только последний слой образа. Образ общий, поэтому пакет появится во всех профилях.
- `ai-box-apt list` выводит записанные пакеты. Чтобы убрать пакет, удалите строку из `packages/apt.txt`.
- В образе установлены `playwright-cli` и системные библиотеки для Chromium из Playwright. По умолчанию `~/.cache/ms-playwright` подключается с хоста через `MOUNTS` (и создаётся при отсутствии), поэтому профили делят уже скачанные браузеры.

## Поиск процессов

`pgrep` и `pkill` в образе — обёртки (`procps-shim.sh`), которые всегда добавляют `--ignore-ancestors`. Без этого `pgrep -f ИМЯ` находит оболочку, запустившую команду: имя есть в её командной строке. Цикл ожидания тогда не завершается, а `pkill -f ИМЯ` убивает собственную оболочку. Два параллельных цикла с одним именем по-прежнему находят друг друга, а команды по SSH используют `pgrep` и `pkill` другого компьютера.

## Antigravity CLI

Профиль с `AGENT=agy` запускает Antigravity CLI в том же образе. Импорт сессий для него не поддерживается.

- **Вход и телеметрия** — см. [README](../README.md#antigravity-cli).
- **Вставка скриншотов.** На Linux/X11 `ai-box` автоматически пробрасывает локальный сокет X11 (`/tmp/.X11-unix/X*`) и `DISPLAY` в контейнер (где установлен `xclip`). На Wayland `host-bridge.py` обрабатывает запросы к `xclip -selection clipboard` через `wl-copy`/`wl-paste`. В WSL `host-bridge.py` перенаправляет `xclip -selection clipboard` (текст, `TARGETS`, `image/png`) в Windows PowerShell (WSLg не синхронизирует картинки в X11, а его X11-буфер может зависать), поэтому вставка картинок работает и в Antigravity CLI.
- **Обновление.** Версия зафиксирована в `Dockerfile.agent` (`AGY_VERSION`, `AGY_URL`, `AGY_SHA512`). Новые значения возьмите из [манифеста](https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/linux_amd64.json) и пересоберите образ.

## Orca

Команда `orca` в контейнере вызывает Orca хоста через мост:

- **WSL**: Orca, установленную в Windows (`orca.exe`). Если установок несколько, перед запуском задайте `AI_BOX_ORCA` с Linux-путём к нужному `orca.exe`.
- **Linux** (например, Omarchy): CLI Orca, который на Linux называется `orca-ide` (имя `orca` там обычно занято экранным диктором GNOME). Мост ищет его в `PATH`, в `~/.local/bin` и в `/opt/{Orca,orca-ide,orca}/resources/bin`. Если CLI не установлен, установите его из Orca или задайте `AI_BOX_ORCA`. Под Hyprland добавьте в `~/.config/hypr/hyprland.lua` правило `o.window("^(orca|orca-ide)$", { render_unfocused = true })`, иначе при переключении на другой рабочий стол compositor перестаёт слать кадры окну Orca и `orca screenshot` падает по таймауту CDP (`the browser page did not draw a frame`).

Новый проект сначала зарегистрируйте: `orca repo add --path /home/user/dev/проект`.

**Пути и файлы** ([ADR 0005](adr/0005-orca-paths-through-bridge.md)). Пути контейнера в аргументах `orca` мост переводит в пути хоста, а пути хоста в выводе — обратно. На Linux пути хоста не переводятся в формат Windows, остальное работает так же:

- Файлы, которые передаёте в Orca (`upload --files`, `--body-file`, `--path` и т. п.), должны лежать в подключённом каталоге (`MOUNTS`), например в проекте. Путь вроде `/tmp/x.png` мост отклоняет с сообщением `ai-box: ... is not in a mounted directory`.
- Файлы, которые Orca создаёт у себя (`screenshot`, `full-screenshot`, `pdf`, скриншоты `computer`, загрузки во временные каталоги), мост копирует в каталог сеанса `/tmp/ai-box-host.*/files/` и подставляет этот путь в вывод, текстовый и `--json`. Каталог доступен в контейнере по тому же пути, что и на хосте, поэтому чат Orca на Linux показывает превью снимков, которые открыл агент; после закрытия сеанса превью может стать недоступным. Для Orca в Windows путь прежний, `/run/ai-box-host/files/`, и превью там не работает. Копии живут до закрытия сеанса; файл больше 300 МБ не копируется — сохраните его сразу в проект (`download --path /home/user/dev/проект/файл`). Файлы и каталоги `/tmp/orca-paste-*`, которые Orca создаёт при вставке в терминал, мост зеркалирует только на чтение и делает доступными по тем же путям `/tmp/orca-paste-*` внутри контейнера.
- Профиль, запущенный в WSL, работает с Orca как с сервером в паре: `orca worktree list --environment "archlinux (WSL)"`, а для вкладок браузера — `--environment ... --worktree id:<id>` или `--page <browserPageId>`. С таким `--environment` пути Linux передаются без перевода.
- Скиллы Orca (`orca-cli` и другие) в профиль ставит `install.sh` из репозитория настроек агентов. Он копирует заглушки Orca, которые `install.sh` выгружает на хосте в WSL, поэтому сначала запустите его на хосте. Заглушки находят CLI через `ORCA_CLI_COMMAND=orca` из образа. `orca skills install` из контейнера ставит скиллы на хост (в Windows или в Linux), а не в профиль.

Чтобы запускать `ai-box` из самой Orca (в режиме терминала — через нужный профиль и его выходной прокси):

1. Назначьте профиль по умолчанию для агента: `ai-box --default agy ИМЯ` (или клавишей `d` в меню `ai-box`).
2. В настройках агента Orca укажите `Command: ai-box-agy` (или `ai-box-claude`), а в `Arguments` оставьте только флаги самого агента (например, `--dangerously-skip-permissions`).
3. При неинтерактивных вызовах без TTY `ai-box` не печатает баннер `Ready:` в `stdout`, отключает PTY (`-T`) и при запуске из домашнего каталога хоста использует `/workspace` без его монтирования.

**Ограничения интеграции с Orca (по коду Orca и ADR 0002):**

- Для Antigravity CLI (`ai-box-agy`) настройка `Command` применяется только в режиме **терминала** Orca. Встроенный чат (Native Chat), обнаружение моделей и индикатор квот (Usage Gauge) в самой Orca игнорируют `Command` (`ignoreAgentCommandSetting: true`) и запускают хостовый `agy` напрямую, предварительно проверяя хостовый токен `~/.gemini/antigravity-cli/antigravity-oauth-token`.
- Для Claude Code (`ai-box-claude`) Native Chat (`claude-sdk`) учитывает настроенный `Command`, а индикатор квот Orca читает каталоги хоста `~/.claude` напрямую.
- Токены OAuth и **состояние агента** профилей намеренно не копируются на хост или в Windows ради UI Orca ([ADR 0002](adr/0002-profile-isolation.md)).

### Computer Use в Hyprland

В локальном сеансе мост дополняет `orca computer list-apps` окнами Hyprland ([ADR 0006](adr/0006-hyprland-host-bridge.md)). На хосте нужны Hyprland с Lua-диспетчерами (проверено на 0.57.2), `hyprctl`, `grim` и `wtype`. Запустите `ai-box` из графической сессии. Выберите PID из списка и подставьте его вместо 1234.

```bash
orca computer list-apps --json
orca computer list-windows --app pid:1234
orca computer get-app-state --app pid:1234 --json
```

Если окон несколько, укажите `--window-id hypr-…` из списка Hyprland. Для окон из дерева доступности сохраняются селекторы Orca. Для селекторов Orca мост сверяет PID и заголовок, для Hyprland проверяет стабильный ID. При неоднозначности ввод отменяется. Для окон без дерева доступности используйте координаты от левого верхнего угла окна. Например, для активного тестового окна с полем ввода в точке (85, 90) выполните

```bash
orca computer click --app pid:1234 --x 85 --y 90
printf '%s' 'Пример' | orca computer type-text --app pid:1234 --text-stdin
orca computer press-key --app pid:1234 --key Return
orca computer hotkey --app pid:1234 --key CmdOrCtrl+L
orca computer scroll --app pid:1234 --x 85 --y 90 --direction down --pages 0.5
```

`hotkey` и `press-key` отклоняют сочетания, назначенные в Hyprland, и системные вроде `Ctrl+Q`. Добавляйте `--allow-system-shortcut`, только если пользователь просил именно это сочетание. Страница `scroll` примерно равна 80% окна и округляется до щелчков колеса, поэтому проверяйте положение по снимку. Для окон, которые видит Orca, `press-key` и `scroll` без `--restore-window` выполняет она сама.

Клик перемещает настоящий курсор. Перед вводом мост проверяет фокус. Чтобы разрешить переключение окна, добавьте `--restore-window`. Во время ввода не переключайте окна. Снимок видимой области может захватить перекрывающие окна. Окно на другом рабочем столе мост не снимает и помечает `isOffscreen`. Если после действия не удалось получить снимок, проверьте состояние перед повтором. Действия по `--element-index`, дополнительные параметры вроде `--modifiers` и команды для удалённых окружений обрабатывает сама Orca.

Тестовое окно можно запустить на хосте, не переключая рабочий стол. В Hyprland 0.57 старый синтаксис `hyprctl dispatch exec "[workspace 9 silent] …"` не работает:

```bash
hyprctl eval 'hl.dispatch(hl.dsp.exec_cmd("zenity --entry", {workspace = "9 silent"}))'
```

На активном рабочем столе новое окно забирает фокус и без `--restore-window`, поэтому ввод в него проходит сразу. Чтобы проверить отказ ввода, выберите окно не в фокусе.

## Старые сессии Claude Code

Сессию, начатую на хосте или в Windows, можно один раз скопировать в профиль и продолжить там:

```bash
cd ~/dev/проект
ai-box ИМЯ --import-sessions --resume UUID   # первый раз
ai-box ИМЯ --resume UUID                     # дальше
```

Исходная история не меняется, синхронизации обратно нет.

## MCP

Готовых MCP нет. Добавляйте их внутри профиля, например `ai-box ИМЯ mcp add --transport http NAME https://YOUR-MCP-ENDPOINT`. Токены храните вне проектов и Git. Такие MCP ходят в сеть через выходной прокси профиля.

**MCP-серверы хоста.** Сервер, который должен работать на хосте (с его аккаунтом, файлами и сетью), разрешите в `~/.config/ai-box/host-mcp.json` на хосте:

```json
{
  "remnawave": {"unix": "/run/user/1000/ai-box-remnawave-mcp.sock"},
  "telegram": {"port": 8765}
}
```

- `unix` — Unix-сокет хоста, за которым stdio-сервер (например, systemd-сокет с `Accept=yes`). В профиле: `claude mcp add -s user remnawave -- host-mcp remnawave`.
- `port` — HTTP-сервер на `127.0.0.1:ПОРТ` хоста. При запуске сессии `agent-entrypoint` открывает тот же порт на `127.0.0.1` в профиле и пробрасывает его на хост, поэтому URL и заголовок `Host` такие же, как на хосте: `claude mcp add -s user --transport http telegram http://127.0.0.1:8765/mcp`. Автопроброс портов на хост такие порты пропускает. Порт общий для сессий профиля: если первая сессия закрылась, следующая займёт его через пару секунд.

Antigravity CLI подключается к тем же точкам: в его конфигурации MCP укажите `"command": "host-mcp", "args": ["remnawave"]` или `"url": "http://127.0.0.1:8765/mcp"`.

**MCP только в нужных проектах.** Сервер из глобальной конфигурации занимает контекст модели в каждой сессии. Remnawave поэтому подключён только в `vpn-ansible`, `remnawave-bedolaga-cabinet`, `remnawave-bedolaga-telegram-bot` и `remnawave-subscription-page`. Пересобирать образ не нужно; уже открытые сессии увидят изменение после перезапуска.

- Claude Code: в каталоге каждого нужного проекта выполните `claude mcp add -s local remnawave -- host-mcp remnawave`, затем уберите глобальную запись: `claude mcp remove -s user remnawave`. Настройка лежит в домашнем томе, поэтому повторите её в каждом новом профиле.
- Antigravity CLI: уберите сервер из `~/.gemini/config/` и положите в нужный проект плагин `.agents/plugins/ai-box-remnawave/` с файлами `plugin.json` и `mcp_config.json`. Он действует во всех профилях. Чтобы он не попал в Git, добавьте каталог в `.git/info/exclude`. Ссылка из `.agents/plugins.json` на каталог вне репозитория не работает: agy такие плагины пропускает.

`host-mcp ИМЯ` передаёт байты через мост хоста (`host-bridge.py`, инструмент `mcp`) только к перечисленным точкам; остальные порты хоста по-прежнему закрыты ([ADR 0003](adr/0003-host-access-default-closed.md)). Файл читается при каждом подключении, изменение порта вступает в силу со следующего запуска `ai-box`. Трафик такого сервера идёт с IP хоста, а не через прокси профиля.

## Остановка и shell

```bash
ai-box --down ИМЯ    # авторизация, сессии и кеши сохраняются
```

Контейнер сессии удаляется, когда агент завершился, терминал закрыт или `ai-box` получил SIGTERM. Шлюз профиля продолжает работать до `--down`. Пока сессия жива, она держит блокировку файла `~/.local/state/ai-box/sessions/КОНТЕЙНЕР.lock`. Если `ai-box` убит через `kill -9`, блокировка освобождается, и следующий запуск любого профиля удаляет брошенный контейнер.

Если после выхода Windows всё ещё показывает высокое потребление `VmmemWSL`, а `docker ps --filter name=agent-run` пуст, память занимает файловый кеш WSL. За его возврат Windows отвечает [`autoMemoryReclaim`](https://learn.microsoft.com/en-us/windows/wsl/wsl-config) в `.wslconfig`.

Shell в свежем контейнере профиля (работает и без запущенной сессии агента):

```bash
ai-box --shell ИМЯ
ai-box --shell           # выбор профиля в меню
```

Shell в уже работающем контейнере из другого терминала:

```bash
docker ps --filter label=com.docker.compose.project=ai-box-ИМЯ --filter label=com.docker.compose.service=agent
docker exec -it CONTAINER_ID bash
```

Не делайте `docker compose down --volumes`: это удалит авторизацию и сессии профиля.
