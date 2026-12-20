# ai-box

ai-box запускает Claude Code или Antigravity CLI в Docker-контейнере под WSL2, и весь трафик агента идёт через ваш SOCKS5-прокси.

Это нужно, чтобы обходить региональные ограничения и держать несколько аккаунтов агентов на одном компьютере. Каждый аккаунт живёт в своём **профиле**, у которого свои прокси, страна, часовой пояс, hostname, авторизация и история. Если прокси упал или страна выхода не та, сеть закрывается: на ваш IP трафик не переключается. Телеметрия агентов отключена.

> [!WARNING]
> ai-box прячет сетевой маршрут агента, но не защищает от него хост. У агента есть Docker, SSH и ваши проекты, а Docker, SSH, ping и браузер Orca ходят в сеть с реального IP хоста. Подробности — в [docs/privacy.md](docs/privacy.md).

## Установка

Нужны WSL2, Docker Engine с Compose, Python 3 с PyYAML (`sudo apt install python3-yaml`) и TUN в ядре.

```bash
test -r /sys/class/misc/tun/dev || sudo modprobe tun
docker version && docker compose version
```

Добавьте команды на `PATH` (или запускайте `./ai-box` из репозитория):

```bash
mkdir -p ~/.local/bin
ln -s "$PWD/ai-box" "$PWD/ai-box-agy" "$PWD/ai-box-claude" ~/.local/bin/
command -v ai-box   # если пусто, добавьте ~/.local/bin в PATH
```

## Первый запуск

Профиль соответствует одному аккаунту агента. Создайте его: последний аргумент — агент, `claude` или `agy`.

```bash
ai-box --new work claude
```

Откроется `$EDITOR`. Укажите прокси, а также страну, часовой пояс и язык, которые ей соответствуют:

```dotenv
SOCKS5_PROXY='socks5://username:password@203.0.113.1:1080'
EXPECTED_EXIT_COUNTRY=NL
TZ=Europe/Amsterdam
BOX_LOCALE=en_US.UTF-8
```

Запускайте агента из каталога проекта. Первый запуск соберёт образы, это займёт несколько минут.

```bash
cd ~/dev/my-project
ai-box work            # аргументы после имени уходят агенту: ai-box work --resume
```

### Claude Code

Откройте ссылку для входа в своём браузере и вставьте полученный код обратно.

### Antigravity CLI

Войдите так же, по ссылке. Затем откройте `/config` и выключите **Enable Telemetry**: эта настройка хранится в аккаунте, и из профиля её не задать.

## Использование

```bash
ai-box                       # меню: Enter — агент, s — bash, p — прокси, d — профиль по умолчанию
ai-box ИМЯ [АРГУМЕНТЫ…]      # запустить агента
ai-box --shell ИМЯ           # bash внутри профиля
ai-box --check ИМЯ           # проверить прокси, DNS и страну без запуска агента
ai-box --down ИМЯ            # остановить; авторизация и сессии сохраняются
ai-box --default claude ИМЯ  # профиль для ai-box-claude / ai-box-agy (Orca)
```

Порты, которые агент открывает в контейнере (например, dev-сервер на `5173`), сами пробрасываются на `localhost` хоста.

Не запускайте `docker compose down --volumes`: эта команда удалит авторизацию и сессии.

## Документация

- [Профили и промежуточные прокси](docs/profiles.md): все настройки профиля, все команды, подписки Mihomo.
- [Что видят серверы Anthropic и Google](docs/privacy.md): что ai-box скрывает и что не может скрыть.
- [Порты, доступ к хосту и SSH](docs/host-access.md)
- [Агенты и инструменты](docs/agents-and-tools.md): рантаймы, системные пакеты (`ai-box-apt`), Orca, импорт старых сессий, MCP, буфер обмена.
- [Проверки](docs/testing.md) и [журнал приёмки](CHECKS.md)
- Архитектурные решения: [docs/adr/](docs/adr/)
