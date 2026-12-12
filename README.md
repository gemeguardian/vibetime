<h1 align="center">
  <a href="https://vibetime.cyou/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/site-mark-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="docs/readme/site-mark-light.svg">
    <img src="docs/readme/site-mark-light.svg" width="25" height="25" alt="">
  </picture> VibeTime
  </a>
</h1>

<p align="center">
  <a href="#подключи-агентов">Установка</a> ·
  <a href="#неделя-в-цифрах">Отчёт</a> ·
  <a href="#agents">Агенты</a> ·
  <a href="#частые-вопросы">FAQ</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/site-title-dark.webp">
    <source media="(prefers-color-scheme: light)" srcset="docs/readme/site-title-light.webp">
    <img src="docs/readme/site-title-light.webp" width="840" alt="Сколько работают твои ИИ-агенты?">
  </picture>
</p>

<p align="center">VibeTime автоматически считает время и токены по каждому проекту.</p>
<p align="center"><a href="https://vibetime.cyou/dashboard"><strong>Попробовать →</strong></a></p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/readme/site-hero-dark.webp">
    <source media="(prefers-color-scheme: light)" srcset="docs/readme/site-hero-light.webp">
    <img src="docs/readme/site-hero-light.webp" width="840" alt="Пример за день: 4 ч 38 мин, 189 600 токенов.">
  </picture>
</p>

<a name="быстрый-старт"></a>

## Подключи агентов

Выполни команду в терминале, войди в аккаунт и выбери, каких агентов отслеживать.

**Linux / macOS**

```sh
curl -fsSL https://vibetime.cyou/install.sh | sh
```

**Windows · PowerShell**

```powershell
irm https://vibetime.cyou/install.ps1 | iex
```

[Скрипт для Linux и macOS](https://vibetime.cyou/install.sh) · [Скрипт для Windows](https://vibetime.cyou/install.ps1) · [Код для установки без браузера](https://vibetime.cyou/account)

1. Войди через GitHub и подтверди код из терминала в браузере.
2. Оставь отмеченными нужных агентов, нажми <kbd>Enter</kbd> и перезапусти их. В Codex CLI подтверди хуки через `/hooks`.
3. После первой задачи открой [отчёт за сегодня](https://vibetime.cyou/dashboard?range=today) или выполни `vibetime today`. Если данных нет, проверь подключение: `vibetime status`.

В заголовок сессии может попасть начало запроса. [Как отключить отправку заголовков и команд](docs/REFERENCE.md#приватность)

## Неделя в цифрах

Смотри, когда работали агенты и сколько токенов потратили. Нажми на проект в «Обзоре», чтобы увидеть его сессии, или открой «Аналитику», чтобы посмотреть состав токенов.

![Дашборд VibeTime на демоданных: 17 ч 4 мин за неделю, 543 тысячи токенов, активность по часам и разбивка по проектам и агентам](docs/dashboard.png)

*В этой демо-неделе: 17 ч 4 мин работы и 543 тысячи токенов. Самый активный день — четверг, 5 ч 20 мин.*

[Открыть интерактивный пример →](https://vibetime.cyou/#preview)

<a name="agents"></a>

## 80+ агентов

Claude Code · Codex CLI · Cursor · Gemini CLI · Copilot CLI · OpenCode

[Найти своего агента →](https://vibetime.cyou/#agents) · [Что собирает каждая интеграция](docs/REFERENCE.md#интеграции)

## Частые вопросы

<details>
<summary>Как считается время?</summary>

Если два агента работали по 10 минут, из них 5 минут одновременно, в отчёте будет **15 минут**. Чтение ответа и пауза до следующего запроса не считаются. [Правила расчёта →](docs/REFERENCE.md#как-считается-время)

</details>

<details>
<summary>Что именно уходит на сервер?</summary>

Клиент отправляет [события](client/event.go). В них нет отдельных полей для содержимого файлов, диффов и ответов модели. Но в событии могут быть пути, имя машины, ветка Git, команда терминала и заголовок сессии. В команду может попасть фрагмент кода. Заголовок может содержать до 80 символов первого запроса.

До первой задачи можно [настроить приватность](docs/REFERENCE.md#приватность): `no_commands` и `no_titles` убирают команды и заголовки, `hide_file_names` маскирует большинство имён файлов, но сохраняет некоторые, например `Dockerfile`. Пути к проектам и рабочим каталогам остаются.

</details>

<details>
<summary>Почему не видно токенов?</summary>

Расход токенов виден только для [интеграций, которые передают эти данные](docs/REFERENCE.md#интеграции).

</details>

<details>
<summary>Моего агента нет в списке</summary>

Для MCP-клиента выполни `vibetime mcp-config`. Локальный MCP видит сессию и изменения файлов в проекте, но не отличает правки агента от ручных. Для своего инструмента можно [отправлять события через API](docs/REFERENCE.md#api).

</details>

## Свой сервер

Нужен **Python 3.11+**. Сайт уже собран. Сервер создаст базу SQLite при запуске. Выполни из корня репозитория в Linux или macOS:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
cp -n config.example.toml config.toml
vibetime-server --config config.toml serve
```

[Локальный сайт](http://127.0.0.1:8777) · [GitHub OAuth для дашборда](docs/REFERENCE.md#аккаунты) · [nginx и systemd](deploy/README.md)

<details>
<summary>Подключить клиент без GitHub</summary>

Открой второй терминал в корне репозитория. Для сборки нужны Go 1.22+ и `sha256sum`.

```sh
./client/build.sh
.venv/bin/vibetime-server --config config.toml install-command
```

По умолчанию команда работает на том же компьютере, где запущен сервер. Для другой машины сначала [настрой HTTPS](deploy/README.md) и укажи `server.public_url`. Код одноразовый и действует час. Не публикуй его.

</details>

---

[vibetime.cyou](https://vibetime.cyou) · [Справочник](docs/REFERENCE.md) · [Команды клиента](docs/REFERENCE.md#команды-клиента) · [API](docs/REFERENCE.md#api) · [Удалённый MCP](docs/REFERENCE.md#удалённый-mcp)<br>
[Конфиг сервера](config.example.toml) · [Разработка](docs/REFERENCE.md#разработка) · [Сторонние компоненты](THIRD_PARTY_NOTICES.md)
