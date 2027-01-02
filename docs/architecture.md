# Архитектура `sa-home-devlab`

Документ описывает топологию служб плагина, систему границ импорта, схему конфигурации TOML, спецификацию проектов (`ProjectSpec`), контракты протокола и гарантии сохранности состояния.

## Топология системы и регистрация плагина

Плагин объявляется в `pyproject.toml` точкой входа `devlab = "sa_home_devlab:PLUGIN"` группы `sa_home_node.plugins`. Объект `PLUGIN` (`src/sa_home_devlab/__init__.py`) регистрирует:

- корневую секцию конфигурации `DevlabConfig` (`[devlab]`);
- три дополнительные секции: `devlab_hub` (`DevlabHubConfig`), `devlab_models` (`DevlabModelsConfig`), `devlab_notify` (`DevlabNotifyConfig`);
- три изолированных процессных службы (`process=True`);
- расширение Telegram-бота (`sa_home_devlab.bot.spec:BOT`);
- группу CLI-подкоманд (`sa_home_devlab.ctl:CTL_COMMANDS`).

| Служба | Точка входа | Режим | Секция конфига | Proto-сокет | Назначение |
|---|---|---|---|---|---|
| `devlab_hub` | `sa_home_devlab.hub.app:run_hub` | `singleton=True`, `process=True` | `[devlab_hub]` | `devlab_hub.socket` | Единый центр состояния роя: HTTP API, MCP JSON-RPC 2.0, bare Git HTTP, SQLite-очередь, эпики, будильник и резервные копии |
| `devlab_models` | `sa_home_devlab.models.app:run_models` | `process=True` (1..N узлов) | `[devlab_models]` | нет | Шлюз OpenAI-совместимого API к провайдерам/моделям, учёт RPM/RPD и координация ресурсов с соседним LLM-сервисом |
| `devlab` | `sa_home_devlab.executor.app:run_executor` | `process=True` (1..N узлов) | `[devlab]` | `devlab.socket` | Исполнитель: прогонщик тестов (`TestWorker`), выделенный `ask`-воркер (`ask/`) и многослотовый агентский воркер (`AgentWorker`) в rootless Podman |

```mermaid
flowchart TD
    NODE["sa-home-node (супервизор и Proto-шина роя)"]
    HUB["devlab_hub (singleton, HTTP :8720 + Proto)"]
    GW1["devlab_models (узел A, HTTP :8721)"]
    GW2["devlab_models (узел B, HTTP :8721)"]
    EX["devlab (исполнитель, Proto + Podman)"]
    BOT["sa-home-telegram (опционально, бот)"]

    NODE --- HUB
    NODE --- EX
    NODE --- BOT
    GW1 <-->|"heartbeat / introspect / shared_used"| HUB
    GW2 <-->|"heartbeat / introspect / shared_used"| HUB
    EX <-->|"claim / post / poll / log / catalog / git"| HUB
    EX -->|"POST /v1/chat/completions"| GW1
    EX -->|"failover"| GW2
    BOT -->|"Proto: owner_* / silence"| HUB
```

Взаимодействие между службами разнесено по двум транспортам:

- **HTTP с Bearer-токенами и проверкой IP узла роя** — для тяжёлого трафика данных и внешних клиентов (`devlab_hub` ↔ `devlab`, `devlab_hub` ↔ `devlab_models`, `devlab` ↔ `devlab_models`, MCP-клиенты и Git).
- **Proto-шина `sa-home-node`** (подробнее: [протокол ядра](https://github.com/sevboa/sa-home-node/blob/main/docs/protocol.md)) — для команд управления роем (`issue_token`, `revoke_token`, `owner_*`, `silence`, `park`), пробуждения спящего исполнителя (`ExecutorWaker`), уведомлений о соседнем процессе (`NeighborGate`) и трансляции событий (`devlab_job`, `devlab_hub_db_corrupt`, `devlab_hub_git_corrupt`).

## Матрица архитектурных границ

Разделение кода на 5 внутренних подпакетов (`hub`, `executor`, `agent`, `models`, `bot`) контролируется статическим AST-анализатором `tools/check_imports.py`. Любая новая запрещённая зависимость приводит к ошибке сборки; удаление учтённого исключения без чистки реестра `tools/legacy_imports.toml` также считается ошибкой (`--stale error` по умолчанию).

| Источник импорта | Разрешено импортировать из `sa_home_devlab` / `sa_home_node` | Запрещено |
|---|---|---|
| `protocol.py` | Только stdlib | Любые импорты из `sa_home_devlab` и `sa_home_node` |
| `wire.py` | Только `sa_home_devlab.protocol` и stdlib | Все остальные модули `sa_home_devlab` и `sa_home_node` |
| `__init__.py` | Корневые модули и только `<внутренний_пакет>.app` | Любые другие подмодули внутренних пакетов |
| Прочие корневые модули (`ctl.py`, `snapshot.py`, `channel.py` и др.) | Корневые модули, `utils`, `hygiene`, `fixups`, `sa_home_node` | Все 5 внутренних пакетов |
| `hub/*` | Корневые модули, `hub/*`, `sa_home_node` | `executor`, `agent`, `models`, `bot` |
| `executor/*` | Корневые модули, `executor/*`, `agent/*`, `fixups/*`, `sa_home_node` | `hub`, `models`, `bot` |
| `agent/*` | Корневые модули, `agent/*`, `hygiene/*`, `utils/*`, `sa_home_node` | `hub`, `executor`, `models`, `bot` |
| `models/*` | Корневые модули, `models/*`, `sa_home_node` | `hub`, `agent`, `executor`, `bot` |
| `bot/*` | Корневые модули, `bot/*`, `sa_home_node`, `sa_home_telegram` | `hub`, `executor`, `agent`, `models` |

### Реестр легаси-исключений (`tools/legacy_imports.toml`)

На текущий момент зафиксированы 13 точечных исключений, предназначенных для поэтапного вынесения общих примитивов в корневой слой:

- `agent/guard.py` → `hub.epic_plan`, `hub.task_parts` (валидация планов эпика и разделов задач)
- `agent/resources.py`, `agent/spec.py` → `executor.spec` (типы секций `ProjectSpec`)
- `executor/app.py`, `executor/wrapper.py`, `neighbor.py` → `models.neighbor` (`NeighborGate`, `NeverFrozen`)
- `executor/ask.py` → `hub.mcp_jobs` (`filled_prompt`)
- `models/gateway.py` → `agent.context` (`REASONING_FIELDS`), `hub.http` (`BEARER_PREFIX`, `Handler`)
- `models/hubclient.py` → `hub.store` (`HEARTBEAT_FRESH_S`, `Principal`, `hash_token`)
- `silence.py` → `hub.errors` (`HubError`)
- `task_template.py` → `hub.task_parts` (`requirements_text`, `check_files_of`, `sources_of`)

## Схема конфигурации TOML

Все секции валидируются Pydantic-моделями из `src/sa_home_devlab/config.py`. Адрес прослушивания для `devlab_hub` и `devlab_models` выбирается функцией `address.resolve_bind_address`: используется явный `bind_host`, а при его отсутствии запускается `address_command` (таймаут 60 с) и берётся первое слово первой непустой строки вывода.

### `[devlab_hub]` (`DevlabHubConfig`)

| Поле | Тип | По умолчанию | Назначение |
|---|---|---|---|
| `socket` | `str` | `"./data/devlab_hub.sock"` | Unix-сокет Proto-сервера `HubService` |
| `port` | `int` | `8720` | TCP-порт HTTP/MCP/Git |
| `data_dir` | `Path` | `Path("/mnt/data/devlab")` | Каталог `hub.sqlite`, `hub.lock`, `git/`, `logs/` и отметки `git.fsck.last` |
| `bind_host` | `str` | `""` | Явный IP-адрес прослушивания |
| `address_command` | `list[str]` | `[]` | Команда вычисления IP-адреса при пустом `bind_host` |
| `mailbox_retention_days` | `int` | `30` | Срок хранения прочитанных сообщений, логов тестов, live-снимков и брошенных веток `wip/*` |
| `stalled_after_min` | `int` | `45` | Порог молчания задания до генерации `stalled` / `executor_offline` / `waiting_model` |
| `stall_check_s` | `float` | `60.0` | Период проверки застоев (`stall_loop`) |
| `executor_node` | `str` | `""` | Имя узла исполнителя для пробуждения через `ExecutorWaker` |
| `hub_node` | `str` | `""` | Имя узла хаба (используется клиентами `nodectl devlab` и Telegram-ботом) |
| `content_dir` | `str` | `""` | Каталог внешнего контента (в частности `devlab_guide.<lang>.md`) |
| `all_jobs_clients` | `list[str]` | `[]` | Клиенты, видящие задания всех пользователей через MCP |
| `upstreams` | `dict[str, str]` | `{}` | Таблица `проект → путь/URL` основного репозитория для `devlab_branches` и `devlab_base` |
| `tools_lang` | `"en" \| "ru"` | `"en"` | Язык описаний инструментов, ресурсов и ошибок MCP |
| `bench_windows` | `list[str]` | `[]` | Временные окна `"HH:MM-HH:MM"` для выдачи заданий с `purpose = "bench"` (пусто = всегда) |
| `webui_url`, `webui_token`, `webui_model` | `str` | `""` | Настройки доставки событий в подписанные чаты Open WebUI |
| `advisor` (`[devlab_hub.advisor]`) | `DevlabAdvisorConfig` | пусто | Советчик при постановке заданий и эпиков: `model` (`""`), `projects` (`[]`), `prompt_file` (`""`), `wait_s` (`45.0`, `0 < wait_s <= 55`), `request_params` (`{}`) |
| `backup_dir` | `Path \| None` | `None` | Каталог резервных копий (по умолчанию `<data_dir>/backups`) |
| `backup_interval_s` | `float` | `3600.0` | Период снятия бэкапа (`0` отключает фоновый цикл) |
| `backup_keep` | `int` | `48` | Число хранимых поколений снимков БД |

### `[devlab_models]` (`DevlabModelsConfig`) и `[devlab_models.<name>]` (`DevlabModelConfig`)

| Поле `[devlab_models]` | Тип | По умолчанию | Назначение |
|---|---|---|---|
| `hub_url`, `hub_token` | `str` | `""` | Адрес хаба и токен роли `gateway` |
| `port` | `int` | `8721` | Порт HTTP-шлюза |
| `bind_host`, `address_command` | `str` / `list[str]` | `""` / `[]` | Адрес прослушивания |
| `data_dir` | `Path` | `Path("./data/devlab_models")` | Каталог SQLite-журнала `ledger.sqlite` |
| `llamacpp_bin` | `str` | `"llama-server"` | Зарезервированный параметр бинарника локального сервера |
| `llamacpp_port_min`, `llamacpp_port_max` | `int` | `8730` / `8749` | Зарезервированный диапазон локальных портов |
| `freeze_max_s` | `float` | `300.0` | Максимальное время заморозки слайса по `NeighborGate` |
| `neighbor_socket` | `str` | `""` | Сокет соседнего LLM-сервиса (fallback `./data/llm.sock` при наличии локальных записей) |

Любая подсекция `[devlab_models.<alias>]` собирается валидатором `_collect_entries` в словарь `entries`:

| Поле `[devlab_models.<alias>]` | Тип | По умолчанию | Назначение |
|---|---|---|---|
| `kind` | `"openai" \| "llamacpp"` | `"openai"` | Тип бэкенда (в `models/backends.py` реализован `"openai"`; `"llamacpp"` принимается схемой и требует `gguf`) |
| `base_url`, `model`, `api_key`, `proxy` | `str` | `""` | Параметры upstream OpenAI-совместимого провайдера |
| `free`, `remote`, `report_cost` | `bool` | `false`, `true`, `false` | Признак бесплатной/удалённой модели и флаг запроса `usage.include = true` |
| `price_in_per_m`, `price_out_per_m` | `float` | `0.0` | Расчётная цена за 1M входных/выходных токенов (если провайдер не вернул `cost`) |
| `rpm`, `rpd`, `context` | `int` | `0` | Ограничения запросов в минуту/сутки и размер контекстного окна |
| `params`, `override` | `dict[str, Any]` | `{}` | Базовые параметры тела запроса и принудительные переопределения поверх запроса клиента |
| `read_timeout_s` | `int` | `300` | Таймаут чтения сокета upstream |
| `shared_key`, `provider_quota` | `bool` | `false` | Учёт общего суточного лимита между шлюзами через хаб и опрос `GET /key` провайдера |
| `keep_reasoning` | `int \| None` | `None` | Сколько последних сообщений `assistant` сохраняют поля `reasoning*` |
| `prompt_set`, `family`, `include_setting`, `use_prompt_style`, `call_adapter` | `str` / `bool` | `"plain"`, `""`, `false`, `false`, `"tool"` | Паспорт модели в каталоге хаба (`family` — семейство модели для выбора правил `<имя>.<family>.md`; `call_adapter`: `tool`, `text`, `text_bracket`) |
| `gguf`, `threads`, `threads_night`, `cpus`, `cpus_night`, `idle_unload_s`, `extra_args` | — | по `LLAMACPP_DEFAULTS` | Поля схемы для `kind = "llamacpp"` |

### `[devlab]` (`DevlabConfig`) и `[devlab.agent_profiles.<name>]` (`DevlabProfileConfig`)

| Поле `[devlab]` | Тип | По умолчанию | Назначение |
|---|---|---|---|
| `socket` | `str` | `"./data/devlab.sock"` | Proto-сокет службы `ExecutorService` |
| `root`, `user`, `work_dir` | `str` | `"/models/sa-home/devlab"`, `"devlab"`, `""` | Корень окружения, пользователь Podman и рабочий каталог (`<root>/executor` по умолчанию) |
| `hub_url`, `hub_token` | `str` | `""` | Адрес хаба и токен роли `executor` |
| `poll_interval_s`, `heartbeat_interval_s` | `float` | `5.0`, `30.0` | Периоды опроса команд и отправки heartbeat |
| `owner_wait_s` | `float` | `3600.0` | Время удержания состояния `busy` после вопроса владельцу |
| `freeze_max_s`, `neighbor_socket` | `float`, `str` | `300.0`, `""` | Заморозка контейнеров через `NeighborGate` (по умолчанию используется `ctx.node_socket`) |
| `switch_url` | `str` | `""` | Опциональный HTTP-адрес внешнего переключателя GPU для `SilenceRelay` |
| `test_image` | `str` | `"docker.io/library/python:3.13-slim"` | Базовый образ по умолчанию |
| `test_cpuset`, `test_cpus`, `test_memory` | `str`, `float`, `str` | `"6-11,18-23"`, `12.0`, `"24g"` | Ресурсы контейнера тестового воркера |
| `agent_cpuset`, `agent_cpus`, `agent_memory` | `str`, `float`, `str` | `"6-11"`, `6.0`, `"12g"` | Суммарные ресурсы агентских слотов (делятся между слотами; минимум памяти на слот `2048m`) |
| `agent_slots` | `int` | `1` (`1..4`) | Число агентских слотов, если не задан `agent_slot_models` |
| `agent_slot_models` | `list["any"\|"local"\|"remote"]` | `[]` (до 4) | Явная специализация слотов по локальным/удалённым моделям |
| `build_timeout_s` | `float` | `1800.0` | Таймаут сборки образа `podman build` |
| `agent_max_steps`, `agent_max_wall_s`, `agent_max_red_runs`, `agent_max_cost_usd`, `agent_max_tokens` | — | `60`, `28800.0`, `5`, `2.0`, `0` | Базовые лимиты стоп-кранов `AgentLimits` |
| `agent_context_tokens`, `agent_reply_tokens`, `agent_reply_cap_tokens`, `agent_finish_nudge_after` | `int` | `16000`, `2000`, `16384`, `3` | Бюджет контекста, резерв ответа, потолок `max_tokens` и порог подсказки финиша |
| `specs_dir` | `str` | `""` | Каталог внешних спецификаций `<project>.toml` и файлов правил |
| `agent_profiles` | `dict[str, DevlabProfileConfig]` | `{}` | Профили ролей агентов (`executor`, `tester`, `architect-answer` и др.) |

Ключевые поля профиля `[devlab.agent_profiles.<name>]`:

- `prompt_file`, `intro_file`, `reminder_file` — пути к файлам роли и переопределений code-mode (поддерживают директивы `<!-- include: <path> -->` через `executor/prompt_parts.py`);
- `max_steps`, `max_wall_s`, `max_tokens` — переопределения лимитов отрезка;
- `write_prefixes`, `write_new_only`, `allow_no_changes`, `allow_ask_owner` — права записи и интерактивности;
- `expect_red`, `plan_check`, `draft_after_reads`, `require_verdict`, `required_text` — режимы стража `FinishGuard`, чтения до черновика и список обязательных подстрок в каждом изменённом файле;
- `code_mode`, `prompt_lang` (`ru`/`en`), `prompt_style` (`cb_v1`..`cb_v5`), `remote_style` (`r1`..`r3`), `call_adapter` (`tool`/`text`/`text_bracket`), `protocol` (легаси-fallback);
- `quick_steps`, `quick_params`, `params` — дополнительные параметры модели на первых шагах и на всём отрезке.

### `[devlab_notify]` (`DevlabNotifyConfig`)

| Поле | Тип | По умолчанию | Назначение |
|---|---|---|---|
| `enabled` | `bool` | `false` | Флаг конфигурации уведомлений |
| `poll_s` | `float` | `30.0` | Параметр периода опроса |
| `facts_max_chars` | `int` | `1500` | Максимальная длина текстового фрагмента в уведомлении Telegram (`DevlabNotifier`) |

## Спецификация проекта (`ProjectSpec`)

Исполнитель загружает правила проекта функцией `executor/spec.py:load_project_spec`:

1. Если задан `devlab.specs_dir` и существует файл `<specs_dir>/<project>.toml`, читается он; файлы правил из `[agent].rules` при этом также берутся из `specs_dir` с проверкой от выхода за корень (`read_external_rule`).
2. Иначе выполняется fallback на файл `.devlab.toml` внутри базового коммита самого репозитория (и файлы правил читаются из того же коммита).

Если у модели в `[devlab_models.<alias>]` задано поле `family`, для каждого файла из `[agent].rules` исполнитель сначала ищет вариант `<имя>.<family>.md` рядом с общим файлом (`executor/agent_job_setup.py:read_rules`), а при его отсутствии берёт общий файл.

Схема `ProjectSpec` (`extra="forbid"` в каждой секции):

```toml
project = "example-service"

[test]
cmd = "pytest -q"
args = []
timeout_s = 1800.0
image = "docker.io/library/python:3.13-slim"
setup = ["pip install -e '.[dev]'"]
setup_files = ["pyproject.toml"]
env = { PIP_DISABLE_PIP_VERSION_CHECK = "1" }

[agent]
rules = ["rules/python.md"]
checks = ["ruff check src tests", "ty check src"]
allowed_commands = ["pytest", "ruff", "ty"]
forbidden_paths = ["pyproject.toml", ".github/"]
secret_paths = [".env*", "secrets/"]
diff_prefixes = ["src/", "tests/"]
allow_remote_models = false
scoped_tests = true
command_timeout_s = 300.0
narrow_test_timeout_s = 300.0
output_chars = 6000

[[agent.resources]]
name = "core"
package = "sa_home_node"
about = "Исходники ядра (только чтение)"

[hygiene]
enabled = true
public = true
forbid_regex = ""
forbid_hint = ""
max_why = 5
max_why_len = 100
exclude_parts = []
py_only = false
```

## Контракты протокола и проволочного формата

Модуль `protocol.py` фиксирует единый словарь системы:

- **Роли:** `client`, `executor`, `gateway`.
- **Типы заданий:** `agent`, `test`, `ask`.
- **Префиксы веток и служебные пути:** `base/`, `wip/`, `agent/`, `epic/`, `archive/`, `test/`; `RESOURCE_DIR = "ref/"` (read-only ресурсы зависимостей); лимит кругов автопочинки финального прогона эпика `EPIC_MAX_FINAL_FIX_ROUNDS = 2`.
- **События шины и подписок:** события шины `devlab_job` (уровни `low` и `high`, включая `limit_warning`), `devlab_hub_db_corrupt`, `devlab_hub_git_corrupt`; тип события подписок Telegram-бота `devlab_notice` (`EVENT_OWNER_NOTICE`).
- **Конечный автомат статусов заданий (`protocol.TRANSITIONS`):**

```mermaid
flowchart LR
    Q["queued"] --> R["running"]
    Q --> S["stopped"]
    R --> W["waiting_owner"]
    R --> D["done"]
    R --> F["failed"]
    R --> S
    R -.->|"requeue (allow_requeue)"| Q
    W --> R
    W --> Q
    W --> F
    W --> S
    D --> Q
    F --> Q
    F --> D
    S --> Q
```

В `wire.py` определены иммутабельные структуры `Job` и `Message`. При сериализации на HTTP (`wire_job`) служебные поля подсчёта активного времени (`active_seconds`, `active_since`) скрываются, а наружу в MCP-представлении (`hub/mcp_views.py:job_view`) отдаётся вычисленное поле `active_s` (с паузой на фазе `model_wait`).

## Гарантии сохранности данных и восстановления

- **БД хаба:** `hub.sqlite` открывается с `synchronous="FULL"` и `PRAGMA quick_check` до включения WAL. Процесс `run_hub` удерживает эксклюзивный `fcntl.flock` на `<data_dir>/hub.lock`; тот же замок проверяется при `nodectl devlab restore-backup`. Раз в час `sqlite_backup.py:create_sqlite_backup` делает консистентный снимок через `sqlite3.backup()`, переводит его в `journal_mode=DELETE`, вызывает `fsync`, проверяет через `?mode=ro&immutable=1` и хранит 48 поколений. При повреждении при старте уходит дедуплицированное событие `devlab_hub_db_corrupt` (маркер `hub.corrupt.notified`).
- **Git-репозитории хаба:** всем bare-репозиториям при создании и при старте (`repos.ensure_repo_config`) выставляется `core.fsync = objects,derived-metadata,reference`; хуки `pre-receive` автоматически обновляются под текущий `sys.executable` (`repos.refresh_hooks`). Фоновая задача `fsck_loop` раз в сутки запускает `git fsck --connectivity-only` с пониженным приоритетом (`ionice -c3`, `nice -n 19`) и публикует `devlab_hub_git_corrupt` при ошибках.
- **Исполнитель:** рабочий каталог защищён `executor.lock`. Состояния слотов (`state.json`, `agent-state.json`, `agent-outbox.json`, `dialog.json`) записываются атомарно (`sa_home_node.files.atomic_write_text` через `executor/state_io.py`). Исходящие сообщения агента буферизуются в `Outbox` и доставляются с повторами при временных сбоях хаба; промежуточные правки периодически коммитятся и отправляются в ветку `wip/<id>` (интервал 30 с), что позволяет продолжить работу после рестарта без потери прогресса.
