<h1 align="center"><img src="docs/readme/mark.svg" width="28" height="28" alt=""> VibeTime</h1>

<p align="center">Смотри, сколько времени и токенов ИИ-агенты тратят на каждый проект.</p>

<p align="center">
  <a href="https://vibetime.cyou/#install"><strong>Подключить агентов</strong></a> ·
  <a href="#пример-отчёта">Пример отчёта</a> ·
  <a href="#свой-сервер">Свой сервер</a>
</p>

![Claude Code работает с 10:00 до 10:10, Codex с 10:05 до 10:15. Пять минут они работают одновременно. Итого 15 минут.](docs/readme/timeline.svg)

**15 минут, а не 20.** Claude Code пишет тесты, а Codex исправляет баг. Пять минут они работают одновременно, и VibeTime [учитывает эти минуты один раз](docs/REFERENCE.md#как-считается-время). Пока оба ждут следующего запроса, счётчик стоит.

## Быстрый старт

Подключи к [vibetime.cyou](https://vibetime.cyou) Claude Code, Codex CLI, Cursor, Gemini CLI, GitHub Copilot или [другой инструмент](docs/REFERENCE.md#интеграции).

**Linux и macOS** · [Посмотреть скрипт](https://vibetime.cyou/install.sh)

```sh
curl -fsSL https://vibetime.cyou/install.sh | sh
```

**Windows · PowerShell** · [Посмотреть скрипт](https://vibetime.cyou/install.ps1)

```powershell
irm https://vibetime.cyou/install.ps1 | iex
```

1. Войди через GitHub. Сверь код в браузере с кодом в терминале и подтверди вход.
2. Оставь отмеченными нужных агентов, нажми <kbd>Enter</kbd> и перезапусти их. В Codex CLI подтверди хуки через `/hooks`.
3. Дай агенту задачу. Когда он закончит, открой [отчёт за сегодня](https://vibetime.cyou/dashboard?range=today) или выполни `vibetime today`.

Если отчёт пуст, проверь подключение командой `vibetime status`. Чтобы изменить выбор агентов, запусти [`vibetime setup`](docs/REFERENCE.md#установка-клиента).

### Какие данные уходят на сервер

Клиент отправляет [события](client/event.go). В них нет отдельных полей для содержимого файлов, диффов и ответов модели. Но в событие могут попасть пути к файлам, имя компьютера, ветка Git, команда терминала и заголовок сессии. В команде может быть код, а в заголовке **до 80 символов первого запроса**.

До первой задачи можно [настроить приватность](docs/REFERENCE.md#приватность): `no_commands` и `no_titles` отключают отправку команд и заголовков, а `hide_file_names` маскирует имена файлов. Пути к проектам и рабочим каталогам останутся видны.

## Пример отчёта

На скриншоте показаны демоданные. За неделю агенты работали **17 ч 4 мин**, из них **11 ч 28 мин** над проектом `atlas`. Какие задачи заняли больше всего времени?

![Недельный отчёт VibeTime на демоданных: активность по часам, 543 тысячи токенов, 14 сессий и разбивка времени по проектам и агентам](docs/dashboard.png)

В [своём отчёте за неделю](https://vibetime.cyou/dashboard?range=last_7_days) нажми на проект в «Обзоре». Откроются только его сессии. Выбери «По времени работы» и раскрой первую: увидишь, какая модель работала и сколько раз она вызывала инструменты.

В «Аналитике» видно, сколько токенов ушло на вход, выход, рассуждения и работу с кэшем. Расход учитывается только для [агентов, которые передают эти данные](docs/REFERENCE.md#интеграции).

## Свой сервер

Нужен **Python 3.11+**. Сайт уже собран, базу SQLite сервер создаст при запуске. В Linux или macOS выполни из корня репозитория:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
cp -n config.example.toml config.toml
vibetime-server --config config.toml serve
```

Открой [локальный сайт](http://127.0.0.1:8777) или [документацию API](http://127.0.0.1:8777/docs). Для входа в дашборд настрой [GitHub OAuth](docs/REFERENCE.md#аккаунты).

### Подключить клиент без GitHub

Во втором терминале из корня репозитория собери клиент и получи команду установки. Для сборки нужны **Go 1.22+** и `sha256sum`.

```sh
./client/build.sh
.venv/bin/vibetime-server --config config.toml install-command
```

Выполни команду для своей ОС. Она содержит одноразовый код, который действует час. Не публикуй его.

---

[Справочник](docs/REFERENCE.md) · [Команды клиента](docs/REFERENCE.md#команды-клиента) · [API](docs/REFERENCE.md#api) · [MCP](docs/REFERENCE.md#удалённый-mcp)<br>
[Настройки сервера](config.example.toml) · [nginx и systemd](deploy/README.md) · [Разработка](docs/REFERENCE.md#разработка) · [Сторонние компоненты](THIRD_PARTY_NOTICES.md)
