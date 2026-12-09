# Проверки — 2026-12-08

Среда проверки: Linux/amd64, Docker Engine 29.10.1, Compose 5.8.1. `/dev/net/tun` отсутствует. Реальные SOCKS5-реквизиты и OAuth-авторизация не предоставлены. Arch/Ubuntu под WSL2 отдельно не запускались.

| Проверка | Результат | Подтверждение / ограничение |
|---|---|---|
| Compose | PASS | `docker compose config --quiet` с фиктивными реквизитами, без вывода секретов |
| Сборка обоих образов | PASS | `docker compose build`; gateway после финальных правок также собран повторно |
| Версии | PASS | Claude 2.1.337, Node 22.23.5, tun2socks 2.7.0 (Go 1.26.3), Unbound 1.17.1-2+deb12u4, nftables 1.0.6-2+deb12u2 |
| Скрипты/конфигурация | PASS | `bash -n`, `unbound-checkconf`, реальные установка и повторная атомарная замена nft-правил в контейнере |
| Автотесты | PASS | 3 теста: валидация/кодирование реквизитов; launcher через symlink и пути с пробелами, аргументы/exit 37; очистка environment |
| Выходной IP/loc прокси | NOT RUN | Нет TUN и настоящего прокси |
| DNS через DoT/SOCKS5 | NOT RUN | Нет TUN и настоящего прокси; конфигурация Unbound валидна, фактический resolv.conf в отдельном CLI проверен |
| Прямой выход при закрытом firewall | PASS | Без TUN в тестовом namespace: прямые TCP и UDP к публичному IP блокируются; drop-счётчик растёт; внешний capture не видит пакетов; Docker DNS 127.0.0.11 недоступен |
| Неверный пароль/порт внешнего прокси | NOT RUN | Нет TUN/прокси; отрицательный тест выше не проверяет SOCKS5 handshake |
| Отказ туннеля, DNS, внешнего прокси и восстановление | NOT RUN | Для полноценного теста нужен сначала работающий туннель |
| Перезапуск gateway при непрерывных запросах | NOT RUN | Нет TUN/прокси; повторное применение nft в одном namespace проверено, но это не тест Docker restart |
| IPv6 и UDP всей цепочки | NOT RUN | Внешний UDP блокируется по выбранной политике, отдельный drop-тест UDP пройден. IPv6 запрещён nft/sysctl, полный тест Compose не выполнен |
| Окружение | PASS | В обоих образах `date +%Z` = CET при Europe/Amsterdam, `locale charmap` = UTF-8; CLI удаляет внедрённые HTTP_PROXY/https_proxy/ANTHROPIC_BASE_URL; `/etc/resolv.conf` = 127.0.0.1 |
| Браузер | PASS | Обе ссылки ведут на /usr/bin/true; xdg-open вернул 0 в CLI без сети |
| Начало ручного OAuth | PASS | Установленный CLI без сети вывел ссылку с origin https://claude.ai, path /oauth/authorize и приглашение Paste code here if prompted; процесс остановлен timeout |
| Полный OAuth/сохранение авторизации | NOT RUN | Нужны сеть через прокси и ручное подтверждение владельцем аккаунта |
| Сохранение файлов состояния | PASS | В отдельном тестовом named volume .claude/state-check и .claude.json пережили пересоздание контейнера, доступны UID/GID 1000:1000. Тестовый volume удалён. Реальные токены не использовались |
| Отсутствие встроенного device ID | PASS | В исходном рабочем образе нет ~/.claude.json; идентификатор не скопирован с хоста |
| Файлы проекта | PASS | Файл из /workspace получил на хосте владельца 1000:1000 |
| Реальное отсутствие телеметрии | NOT RUN | Три переменные подтверждены официальной документацией и заданы в Compose; авторизованный сетевой сеанс не выполнялся |

Обезличенный результат `tests/firewall.sh` на итоговом образе:

```text
unbound-checkconf: no errors
0 packets captured
0 packets received by filter
0 packets dropped by kernel
PASS: nft install/reapply, direct TCP/UDP and Docker DNS blocked;
captured=0; capture drops=0; firewall drop counter increased
```

Это проверка закрытой политики без туннеля, а не доказательство всех свойств работающего SOCKS5-канала. Неразрешённых обнаруженных дефектов в выполненных проверках нет; непроверенные свойства перечислены выше.

Повторение доступной части:

```bash
python3 tests/check.py
bash -n entrypoint.sh claude-entrypoint.sh claude-box tests/firewall.sh
SOCKS5_HOST=203.0.113.1 SOCKS5_PORT=1080 SOCKS5_USER=test SOCKS5_PASS=test docker compose config --quiet
# После сборки образов; фиктивные данные заданы внутри теста:
docker run --rm --cap-drop ALL --cap-add NET_ADMIN --cap-add CHOWN \
  --cap-add NET_RAW --cap-add SETUID --cap-add SETGID --entrypoint bash \
  -v "$PWD/tests/firewall.sh:/test:ro" claude-box-vpn-gateway /test
```

NET_RAW/SETUID/SETGID в последней команде нужны для тестового tcpdump; они не добавляют NET_RAW рабочим Compose-сервисам. Команды полной сетевой приёмки, включая capture во время отказов и перезапуска, находятся в README.
