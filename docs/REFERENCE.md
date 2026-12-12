# VibeTime: справочник

[Быстрый старт](../README.md) · [Интеграции](#интеграции) · [Команды клиента](#команды-клиента) · [Приватность](#приватность) · [Расчёт времени](#как-считается-время) · [API](#api) · [Аккаунты](#аккаунты) · [Разработка](#разработка)

[Клиент на Go](../client/) получает события от агентов через хуки, плагины или MCP.
Он сохраняет их в локальной очереди `~/.vibetime/queue` и в фоне отправляет на [сервер](../vibetime/)
через `POST /api/v1/events`. Сервер на Python хранит данные в SQLite, считает статистику
и отдаёт сайт и API.

## Установка клиента

Для [vibetime.cyou](https://vibetime.cyou/#install) используй [команды из README](../README.md#быстрый-старт).
Для своего сервера сначала собери клиенты из корня проекта: `./client/build.sh` (Go 1.22+, `sha256sum`).
Скрипт создаёт в `dist/` сборки для Linux, macOS и Windows на amd64 и arm64.
Открой главную страницу **своего сервера** и скопируй команду для нужной ОС.
Чтобы подключить владельца локально без OAuth, используй [одноразовый код](../README.md#свой-сервер).

В обычном режиме клиент покажет ссылку и код. Сверь код в браузере и подтверди вход.
Машина получит отдельный токен, который можно отозвать на странице `/account`.
Без браузера на целевой машине выбери «Подключить машину» на странице `/account` на другом устройстве.
Выданный код действует один час и подходит для одной установки. Не публикуй его.

Скрипт скачивает бинарник в `~/.vibetime/bin` и запускает `vibetime setup`. Если терминал
не находит `vibetime`, добавь этот каталог в `PATH` и открой новый терминал.
Стрелки перемещают курсор, пробел меняет выбор, `a` выбирает всё, `n` снимает все отметки,
Enter применяет изменения, Esc отменяет. В простом текстовом режиме можно вводить номера
(`1 3 5-7`). Снятая отметка у уже подключённого инструмента удаляет интеграцию.

Выбор сохраняется в поле `skipped` файла `~/.vibetime/config.json`. Неинтерактивный запуск
(`--yes`, без терминала или при обновлении) учитывает этот список. Резервные копии
конфигураций хранятся в `~/.vibetime/backups`. После установки нового агента повтори
`vibetime setup` и перезапусти его. Новые инструменты отмечены по умолчанию.

## Интеграции

Команда `vibetime integrations` показывает список для установленной версии.
Доступные события зависят от инструмента. Например, если агент не сообщает токены,
их расход в отчёте будет неполным. В таблице «промпты» означает события отправки запросов;
см. также [что может попасть в заголовок](#приватность).

| Инструмент | Способ | Что считается |
|---|---|---|
| Claude Code | hooks `~/.claude/settings.json` | промпты, инструменты, файлы, токены, модель, сабагенты |
| Codex CLI | hooks `~/.codex/hooks.json` (одобрить в `/hooks`) | промпты, инструменты, патчи, токены |
| Cursor (IDE + CLI) | hooks `~/.cursor/hooks.json` | промпты, правки файлов, команды |
| Gemini CLI | hooks `~/.gemini/settings.json` | промпты, инструменты, модель, токены |
| Antigravity (приложение, IDE, CLI `agy`) | hooks `~/.gemini/config/hooks.json` | промпты, инструменты (из транскрипта), модель |
| GitHub Copilot CLI + VS Code (Copilot agent) | hooks `~/.copilot/hooks/vibetime.json` (VS Code отличается по процессу extension host) | промпты, инструменты |
| Qwen Code | hooks `~/.qwen/settings.json` | промпты, инструменты, модель |
| Factory Droid | hooks `~/.factory/hooks.json` | промпты, инструменты |
| Augment (Auggie CLI) | hooks `~/.augment/settings.json` | промпты, инструменты |
| Qoder (CLI, IDE, JetBrains-плагин), CodeBuddy Code | hooks `~/.qoder/settings.json`, `~/.codebuddy/settings.json` | промпты, инструменты |
| Letta Code | hooks `~/.letta/settings.json` | промпты, инструменты |
| Grok CLI | hooks `~/.grok/user-settings.json` | промпты, инструменты |
| Crush | hooks в `~/.config/crush/crush.json` | промпты, инструменты, ошибки |
| Mistral Vibe | hooks `~/.vibe/hooks.toml` | инструменты, ходы (промпт-хука нет — время хода от первого инструмента) |
| Kiro CLI, Kiro IDE (1.0+) | hooks `~/.kiro/hooks/vibetime.json` (общий файл) | промпты, инструменты |
| Claw Code | hooks `PostToolUse`/`PostToolUseFailure` в settings + MCP `vibetime mcp` (сессия) | инструменты, сессия |
| Poolside (`pool`) | hooks в `~/.config/poolside/settings.yaml` | промпты, инструменты, время хода |
| Muse Code (Meta) | hooks в `~/.config/muse/settings.json` (Claude-формат, `PostLLMCall` — токены) | промпты, инструменты, токены, модель, время хода |
| Xum (Mux) | скрипт `~/.xum/tool_post` (только trusted-проекты) + MCP `vibetime mcp` | инструменты, сессия |
| Windsurf / Devin Desktop | hooks `~/.codeium/windsurf/hooks.json` | промпты, чтение/запись кода, команды |
| OpenCode, Kilo Code CLI | плагин `~/.config/<app>/plugin(s)/vibetime.js` | промпты, инструменты, токены, длительность ответов |
| Amp | плагин `~/.config/amp/plugins/vibetime.ts` | промпты, инструменты, токены |
| Pi | расширение `~/.pi/agent/extensions/vibetime.js` | промпты, инструменты, токены |
| Cline CLI | плагин `~/.cline/plugins/vibetime.js` | промпты, инструменты, токены |
| Devin for Terminal (CLI + Desktop) | hooks в `~/.config/devin/config.json` (`%APPDATA%\devin`) | промпты, инструменты |
| iFlow CLI | hooks `~/.iflow/settings.json` | промпты, инструменты |
| Cortex Code (Snowflake CoCo) | hooks `~/.snowflake/cortex/hooks.json` | промпты, инструменты |
| Tabnine CLI | hooks `~/.tabnine/agent/settings.json` | промпты, инструменты |
| Firebender | hooks `~/.firebender/hooks.json` | инструменты, правки файлов |
| Kimi Code CLI | `[[hooks]]` в `~/.kimi-code/config.toml` (или `~/.kimi`) | промпты, инструменты, ошибки |
| Aider | `notifications-command` в `~/.aider.conf.yml` | конец каждого ответа |
| ZCode (CLI + app) | hooks `~/.zcode/cli/config.json` | промпты, инструменты, ошибки |
| Command Code | hooks `~/.commandcode/settings.json` | сессии, инструменты, конец ответа |
| Deep Agents Code (LangChain) | hooks `~/.deepagents/hooks.json` | промпты, инструменты, ошибки |
| OpenHands CLI | hooks `~/.openhands/hooks.json` | промпты, инструменты |
| Neovate Code | плагин `~/.neovate/plugins/vibetime.js` | промпты, инструменты, токены, модель |
| IBM Bob (IDE) | hooks `~/.bob/settings/settings.json` | промпты, инструменты |
| Autohand Code | hooks в `~/.autohand/config.json` | промпты, инструменты, модель |
| DeepSeek Harness (dsh) | плагин `~/.dsh/vibetime-dsh.mjs` + строка в `~/.dsh/cordis.patch.yml` (все профили) | промпты, инструменты |
| oh-my-pi (omp) | расширение `~/.omp/agent/extensions/vibetime.js` | промпты, инструменты, модель |
| Open Interpreter | хуки `~/.openinterpreter/hooks.json` (подтвердить в `/hooks`) | промпты, инструменты |
| DeepSeek Reasonix | хуки в `~/.reasonix/settings.json` | промпты, инструменты |
| DeepCode (HKUDS) | хуки `~/.deepcode/hooks.json` | промпты, инструменты |
| OpenHarness | хуки в `~/.openharness/settings.json` | промпты, инструменты |
| jcode | `[hooks]` в `~/.jcode/config.toml` | сессии, ходы, инструменты |
| Codewhale (ex DeepSeek TUI) | `[[hooks.hooks]]` в `~/.codewhale/config.toml` | промпты, инструменты, модель |
| Claurst | хуки в `~/.claurst/settings.json` (или `~/.config/claurst`) | промпты, инструменты |
| Qoder CN | хуки в `~/.qoder-cn/settings.json` | промпты, инструменты |
| MiMo Code | плагин `~/.config/mimocode/plugins/vibetime.js` | промпты, инструменты, токены |
| OpenClaw | плагин `~/.openclaw/vibetime-plugin` + `plugins.load.paths`/`entries` в `openclaw.json` (доступ к хукам диалога) | промпты, инструменты, модель, время хода |
| Cline (VS Code / JetBrains) | hook-скрипты `Documents/Cline/Hooks/<Event>` | задачи, промпты, инструменты, модель |
| Continue | hooks `~/.continue/settings.json` (cn) + MCP для IDE-расширения | промпты, инструменты |
| Goose | плагин-хуки `~/.agents/plugins/vibetime/hooks/hooks.json` (goose ≥ 1.34; старше — MCP) | промпты, инструменты, ходы |
| Kode | hooks `~/.kode/settings.json` | промпты, инструменты |
| Mastra Code | hooks `~/.mastracode/hooks.json` | промпты, инструменты, ходы |
| Hermes Agent | плагин `~/.hermes/plugins/vibetime` (+ `plugins.enabled`) | промпты, инструменты, токены, модель |
| Junie CLI | hooks `~/.junie/config.json` (EAP-сборки) + MCP для IDE-плагина | промпты, инструменты, ходы |
| Grok Build | hooks `~/.grok/hooks/vibetime.json` | промпты, инструменты, ходы |
| Rovo Dev CLI | `eventHooks` в `~/.rovodev/config.yml` | промпты, инструменты, ходы |
| Trae / Trae CN | hooks `~/.trae/hooks.json` / `~/.trae-cn/hooks.json` | промпты, инструменты, ходы |
| Claude Desktop (вкладка Code) | те же хуки Claude Code, сессии помечаются отдельно | промпты, инструменты, токены, модель |
| AiderDesk | расширение `~/.aider-desk/extensions/vibetime.js` | промпты, инструменты, модель |
| gptme | плагин `~/.vibetime/gptme` + `[plugins] paths` в config.toml | промпты, инструменты |
| GitLab Duo CLI | хуки `~/.gitlab/duo/hooks/vibetime.json` и фоновый `duo-watch` для локального архива сессии; при завершении сессии используется архив или `duo export` | промпты, инструменты с файлами и командами, ходы, заголовки |
| Every Code (хуки только per-project), Roo Code, Zoo Code, Warp и Warp Agent CLI (`~/.warp/.mcp.json`, хуков нет), Codebuff / Freebuff (`~/.agents/mcp.json`, хуков и плагинов нет), Zed, Claude Desktop (чат), Visual Studio, Amazon Q (IDE), Blackbox CLI, Pochi, ForgeCode, JetBrains AI Assistant, Refact.ai (`~/.config/refact/integrations.d`), GitHub Copilot в JetBrains и Xcode (`~/.config/github-copilot/<ide>/mcp.json`; хуки JetBrains читаются только из `.github/hooks` репозитория, глобальных нет), любой MCP-клиент | MCP `vibetime mcp` | сессия + правки файлов в проекте (watcher) |

Для клиента без готовой интеграции `vibetime mcp-config` печатает JSON для ручного подключения.
Локальный `vibetime mcp` не предоставляет модели инструментов. Он отслеживает сессию и изменения
файлов в рабочем каталоге: по таким изменениям нельзя надёжно отличить работу агента от ручных правок.
Это не то же самое, что [удалённый MCP](#удалённый-mcp).

Без локальных хуков, плагинов или подходящего MCP клиент не видит активность в веб-конструкторах
и облачных агентах. Для своего инструмента можно передавать события [через API](#api).

## Команды клиента

```sh
vibetime setup                              # выбрать интеграции
vibetime setup --only claude-code,opencode  # установить только указанные
vibetime setup --skip cursor --machine laptop --lang ru
vibetime login --no-browser                 # показать ссылку и код, не открывая браузер
vibetime logout                             # отозвать токен машины
vibetime status                             # сервер, очередь и последнее событие
vibetime today                              # отчёт за сегодня
vibetime stats --range last_7_days --json
vibetime integrations                       # список поддерживаемых инструментов
vibetime update                             # обновление с настроенного сервера
vibetime heartbeat --agent my-tool --file src/main.rs
```

`vibetime uninstall --only cursor,codex` отключает отдельные интеграции и запоминает выбор.
`vibetime uninstall` отключает все интеграции. **`vibetime uninstall --purge`** дополнительно
пытается отправить очередь и удаляет каталог `~/.vibetime`, включая резервные копии, а также ссылку
на клиент или запись в пользовательском `PATH`. Перед этим проверь очередь через `vibetime status`.

## Приватность

[Формат события](../client/event.go) содержит время, тип события, агента, сессию, инструмент,
модель и доступные счётчики токенов и правок. Клиент также может отправить имя машины, ОС,
архитектуру, версию, ветку Git, пути к проекту, рабочему каталогу и файлам.
Содержимое файлов, диффы и ответы модели не передаются как отдельные поля.
Но в команде или заголовке могут оказаться фрагменты кода, запроса или другие чувствительные данные.

Чтобы ограничить передачу **до начала работы**, добавь нужные поля в существующий
`~/.vibetime/config.json` (или `$VIBETIME_HOME/config.json`). Не заменяй весь файл:
в нём уже есть адрес сервера, токен и список интеграций.

| Поле со значением `true` | Действие |
| --- | --- |
| `hide_file_names` | Маскирует пути в `files[].path`: вместо `src/app.py` остаётся `file.py`. Некоторые имена без расширения, например `Dockerfile`, сохраняются для определения языка. |
| `no_commands` | Убирает поле `command`. Иначе в него может попасть начало команды терминала, до 200 символов при обработке вызова инструмента. |
| `no_titles` | Убирает поле `title`. Заголовок может прийти от агента или формироваться из первых 80 символов первого запроса, включая короткий запрос целиком. |

Эти настройки не скрывают пути к проектам и рабочим каталогам, имя машины или ветку.
Они применяются к новым событиям **до записи в очередь** и не меняют уже сохранённые записи.
После правки перезапусти агентов. Не публикуй конфиг, очередь или резервные копии.

## Как считается время

VibeTime восстанавливает интервалы работы по событиям каждой сессии. Запрос, вызов инструмента,
правка файла или шаг модели могут начать интервал. Следующее рабочее событие или конец ответа
подтверждают его. Открытие сессии само по себе не добавляет времени. Смена заголовка или служебный
запрос MCP могут продолжить начатый интервал, но не открывают новый.

По умолчанию действуют такие лимиты в разделе `[tracking]`:

| Настройка | Значение | Когда применяется |
| --- | ---: | --- |
| `timeout_minutes` | 15 мин | Пауза между событиями внутри ответа. |
| `ai_gap_minutes` | 5 мин | Пауза между вызовами инструментов, если нет событий начала и конца ответа. |
| `max_turn_minutes` | 30 мин | Предел для восстановления долгого ответа по длительности, которую передал агент. |

Если пауза дольше лимита, она исключается целиком. Интервалы всех сессий объединяются:
[в тесте с двумя агентами](../tests/test_time.py) сессии 10:00–10:10 и 10:05–10:15 дают
один интервал 10:00–10:15. Время между окончанием ответа и следующим запросом не учитывается.

**Почему счётчик иногда уменьшается?** Во время ответа последняя пауза учитывается предварительно.
Если следом пришёл новый запрос или истёк лимит без подтверждения работы, пауза вычитается.
Сайт обновляет счётчик между запросами к серверу по полям `live_from_ms` и `live_until_ms`
из `/api/v1/stats`. Если часы клиента спешат, сервер ограничивает время события своим текущим временем.

Для импортированной истории без явных типов событий сообщение пользователя считается запросом,
остальное считается работой. Язык определяется по расширениям файлов, проект по корню репозитория.
Для серверов Pterodactyl можно получать имена из панели.

## Сервер

[Запуск из исходников](../README.md#свой-сервер) · [Примеры nginx и systemd](../deploy/README.md)

Команды ниже выполняются по отдельности из корня репозитория в активированном виртуальном окружении.
При нестандартном пути к конфигу укажи `--config путь/к/config.toml` **перед** подкомандой.

```sh
vibetime-server serve
vibetime-server install-command    # одноразовый код установки клиента
vibetime-server today --lang ru
vibetime-server stats --range all_time --machine laptop --json
vibetime-server flags --days 30    # дни с необычной активностью
vibetime-server users              # учётные записи
```

Для запуска нескольких процессов укажи, например, `workers = 4` в разделе `[server]`. Процессы
сверяют кэш статистики и контекст сессий по журналу `changes` в базе пользователя.
В этом режиме `systemctl reload vibetime` заменяет процессы по одному.
`access_log = false`, если запросы и так пишет nginx; статику `/assets/` он отдаёт сам
(`deploy/nginx.conf`). Лимиты на вход считаются по адресу клиента (`X-Real-IP`): если перед nginx
стоит ещё один TCP-прокси (stream с `ssl_preread`), передавай адрес по PROXY protocol, иначе все
пользователи делят один адрес.

## API

Открой `/docs` для интерактивной документации или `/openapi.json` для схемы.
Для проверки запущенного сервера без авторизации достаточно `GET /api/v1/health`.

Для запросов к статистике используй `Authorization: Bearer <token>` или `X-API-Key`.
Подойдут API-ключ со страницы `/account` с правом чтения, токен машины или серверный ключ
владельца при `[auth] legacy_key = true`. Браузер использует cookie. Не помещай секреты
в URL: они могут попасть в историю и журналы.

Пример локальной проверки без GitHub OAuth с настройками по умолчанию. Запускай во втором
терминале из корня репозитория, не публикуй значение ключа владельца.

```sh
key=$(.venv/bin/vibetime-server --config config.toml key)
curl -fsS -H "Authorization: Bearer $key" 'http://127.0.0.1:8777/api/v1/stats/today?lang=ru'
curl -fsS -H "Authorization: Bearer $key" 'http://127.0.0.1:8777/api/v1/summaries?range=this_month'
curl -fsS -H "Authorization: Bearer $key" 'http://127.0.0.1:8777/api/v1/sessions?sort=active&limit=10'
unset key
```

Эндпоинты (`/api/v1`): `events` (POST, приём от клиентов), `health`, `ping`, `status`, `client`,
`stats`, `stats/today`, `stats/{range}`, `status_bar/today`, `languages`, `projects`, `agents`,
`models`, `machines`, `summaries`, `durations`, `insights/hours`, `calendar`, `streaks`,
`sessions`, `sessions/{id}`, `badge.svg`; плюс `/install.sh`, `/install.ps1`,
`/download/{os}/{arch}`.

Общие параметры: `range` (today, yesterday, this_week, last_7_days, last_30_days, this_month,
last_6_months, this_year, all_time, …), `start`/`end`, `tz`, `lang=en|ru`, `timeout` (лимит паузы внутри ответа, мин),
фильтры `agent`, `project`, `language`, `model`, `machine`.

Для своего инструмента можно отправить `POST /api/v1/events` с массивом `events`
по [схеме EventsIn](../vibetime/api/schemas.py) или передать события в формате JSONL
на стандартный ввод `vibetime ingest --agent my-tool`.

### Антиабуз

- **Окно приёма — 30 дней** (`[tracking] max_event_age_days`). Более старые события пропускаются
  (`too_old` в ответе `POST /api/v1/events`).
  При очистке локальной очереди клиент оставляет до 50 МБ событий не старше 30 дней.
- **Лимиты на аккаунт** (`[limits]`): 300 запросов в минуту, 50 000 событий в час и 200 000 в сутки. Сверх лимита сервер отвечает `429` с
  `Retry-After`. Клиент оставляет события в очереди и досылает их позже.
- **Пометки подозрительных дней**: больше 16 ч в день 3+ дня подряд, сессия с событиями через равные
  промежутки (как у скрипта), час работы ИИ почти без событий или без единого вызова инструмента,
  токена и правки. Публичный профиль обводит такие дни на календаре, время не меняется. Список по всем
  аккаунтам: `vibetime-server flags --days 30` (`--user login`, `--json`).

## Сайт

Сервер раздаёт HTML, CSS и JS из [vibetime/site/](../vibetime/site/). Для запуска сайта Node.js не нужен.

- `/`: установка, пример отчёта, поиск по агентам.
- `/dashboard`: время, токены, активность по часам, проекты, языки, модели и сессии. Например, `/dashboard?range=last_30_days`.
- `/login`: вход через GitHub. `/activate`: подтверждение кода от клиента.
- `/account`: профиль, устройства, ключи, сеансы и экспорт. `/u/<login>`: публичный профиль, если владелец его включил.

Сайт поддерживает русский и английский языки, светлую, тёмную и системную темы,
а также `prefers-reduced-motion`. Шрифты Roboto Flex и Geist Mono хранятся локально.
[Источники шрифтов и иконок](../THIRD_PARTY_NOTICES.md) · [Сборка ресурсов](#разработка)

## Удалённый MCP

В клиенте со Streamable HTTP и OAuth подключи `https://vibe.example.com/mcp`, войди в аккаунт
и подтверди доступ. Для клиента без OAuth создай MCP-ключ на `/account` и передавай
в заголовке `Authorization: Bearer <key>` или `X-API-Key`.

Запрос `initialize` начинает сессию. Сервер учитывает вызовы инструментов MCP, но не видит
всю переписку в чате. Идентификатор агента определяется по имени клиента (Claude, ChatGPT,
Android Studio) или через параметр `?agent=<id>`.

Доступные инструменты: `vibetime_stats`, `vibetime_daily`, `vibetime_sessions`,
`vibetime_streaks`, `vibetime_hours`, `vibetime_status`.

## Аккаунты

Интерфейс `/login` предлагает вход через GitHub. Серверный ключ для API не заменяет
настройку GitHub OAuth в веб-интерфейсе. У каждого пользователя своя база
`data/users/<id>.db`; у владельца (пользователя № 1) она находится в `data/vibetime.db`.

1. Создай GitHub OAuth App с домашней страницей `https://vibe.example.com` и адресом возврата `https://vibe.example.com/auth/github/callback`. При локальной разработке вместо `https://vibe.example.com` используй `http://127.0.0.1:8777` в обоих адресах.
2. Задай `server.public_url` для своего адреса и заполни **существующий** раздел `[auth]` в `config.toml`. Укажи свой логин в `owner`, чтобы открыть базу владельца, а не новый аккаунт.
3. Передай секрет через переменную окружения `VIBETIME_GITHUB_CLIENT_SECRET` процессу сервера и перезапусти его. Открой `/login` и войди через GitHub.

```toml
[auth]
github_client_id = "YOUR_GITHUB_OAUTH_CLIENT_ID"
owner = "my-github-login"
signup = "allowlist"      # allowlist | open | closed
allow = ["friend1"]       # дополнительные логины при allowlist
legacy_key = true         # серверный ключ действует от имени владельца
```

Когда машины подключены через токены и серверный ключ больше не нужен, задай
`legacy_key = false`. Команды администратора: `vibetime-server users`,
`vibetime-server disable <login>` и `vibetime-server enable <login>`.

## Конфиг сервера

`config.toml` (локальный, не в git; шаблон: [config.example.toml](../config.example.toml)): `public_url`, часовой пояс, таймауты, `ignore_agents`, алиасы/игнор проектов, `[agents.labels]` — имена своих агентов.

### Свои (приватные) агенты

Агенты, которых не должно быть в репозитории, кладутся в папку `data/agents/` (она в `.gitignore`; путь меняется через `[agents] dir`). Один агент — один файл `<id>.toml`, где `<id>` — то, что агент шлёт в поле `agent`:

```toml
# data/agents/my-agent.toml
name = "My Agent"
# icon = "logo.svg"   # по умолчанию берётся my-agent.svg рядом, если есть
# mcp_client = "my ?agent"   # регулярка по имени клиента удалённого MCP (clientInfo.name)
```

Иконка — любой SVG (скрипты и обработчики вырезаются). Сервер подхватывает папку при старте (`systemctl restart vibetime`), дашборд получает список через `GET /api/v1/agents` (по ключу) — на публичных страницах их нет.

## Разработка

Из корня репозитория после [создания виртуального окружения](../README.md#свой-сервер):

```sh
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/pytest -q
(cd client && go test ./...)
```

Сборка клиента: `./client/build.sh` (Go 1.22+, `sha256sum`).
Если нужно обновить иконки, шрифты и цветовые токены сайта, установи Node.js и npm,
затем запусти `./web/build.sh`. Результат хранится в `vibetime/site/assets/`.

Не добавляй в git `config.toml`, ключи, базы, логи, дампы и приватные настройки.
