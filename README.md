# sa-home-devlab

Мастерская автономных агентов-разработчиков и изолированных прогонов тестов, реализованная как плагин [sa-home-node](https://github.com/sevboa/sa-home-node) (точка входа `devlab` в группе `sa_home_node.plugins`).

Плагин добавляет в рой три системные службы — центральный хаб заданий (`devlab_hub`), шлюз моделей (`devlab_models`) и многослотовый исполнитель (`devlab`), — а также опциональную интеграцию с Telegram-ботом (`[bot]`), HTTP MCP JSON-RPC 2.0 на стороне хаба, stdio MCP-сервер канала событий (`sa_home_devlab.channel`, extra `[mcp]`), расширение CLI `nodectl devlab` (10 подкоманд) и встроенный проверяльщик гигиены кода `sa_home_devlab.hygiene`.

## Экосистема `sa-home`

| Репозиторий / слой | Статус | Назначение |
|---|---|---|
| [`sa-home-node`](https://github.com/sevboa/sa-home-node) | публичный | Ядро роя: супервизор служб, Proto-шина, сеть узлов, система плагинов, фиксапов и CLI `nodectl` |
| [`sa-home-telegram`](https://github.com/sevboa/sa-home-telegram) | публичный | Опциональный плагин Telegram-бота (подключается через extra `[bot]`) |
| **`sa-home-devlab`** | публичный | Этот репозиторий: хаб заданий, шлюз моделей, Podman-исполнитель и цикл агента |
| Внешний каталог контента и спецификаций | приватный / внешний | Промпты агентов, каталоги моделей и спецификации проектов (`<project>.toml`), подключаемые через `content_dir` и `specs_dir` |
| [`sa-home-bot`](https://github.com/sevboa/sa-home-bot) | публичный, архив | Исходный монолитный прототип, из которого выделены плагины |

## Архитектура

```mermaid
flowchart LR
    subgraph Clients["Клиенты и интерфейсы"]
        MCP["Внешние MCP-клиенты (HTTP JSON-RPC 2.0)"]
        CLI["nodectl devlab (10 подкоманд)"]
        CHAN["sa_home_devlab.channel (stdio MCP)"]
        TG["Telegram-бот (sa-home-telegram)"]
    end

    subgraph Hub["devlab_hub (singleton)"]
        HUB_HTTP["HTTP API + /mcp + /git/*.git (pre-receive ACL)"]
        HUB_Q["SQLite WAL v4 + Priority Queue + Epics DAG + Advisor"]
        HUB_DUR["Backup (sqlite3.backup) + git fsck + ExecutorWaker"]
        HUB_HTTP --- HUB_Q
        HUB_Q --- HUB_DUR
    end

    subgraph Exec["devlab Executor (multi-slot)"]
        TW["TestWorker (test + flaky rerun)"]
        ASK["TestWorker (ask, каталог ask/)"]
        AW["AgentWorker x N (1..4 слота)"]
        POD["Rootless Podman --network none (/usr/local/libexec/sa-home-devlab)"]
        LOOP["AgentLoop + 8 стоп-кранов Crane + FinishGuard"]
        AW --- LOOP
        LOOP --- POD
        TW --- POD
    end

    subgraph GW["devlab_models Gateway"]
        GW_AUTH["Auth через Hub /api/introspect"]
        GW_QUOTA["RPM (RateWindow) + RPD (SQLite Ledger) + Shared Quota"]
        GW_BACK["OpenAiBackend + UsageSniffer + NeighborGate / SliceControl"]
        GW_AUTH --- GW_QUOTA
        GW_QUOTA --- GW_BACK
    end

    MCP --> HUB_HTTP
    CLI --> HUB_HTTP
    CLI -->|"Proto (drain)"| Exec
    TG -->|"Proto (owner_*)"| Hub
    Hub -->|"Proto bus (devlab_job)"| CHAN
    TW <-->|"claim / post / poll / log / git"| HUB_HTTP
    ASK <-->|"claim / post / poll"| HUB_HTTP
    AW <-->|"claim / post / poll / log / git"| HUB_HTTP
    AW -->|"POST /v1/chat/completions"| GW_AUTH
    ASK -->|"ask -> /v1/chat/completions"| GW_AUTH
    GW_AUTH <-->|"heartbeat / introspect"| HUB_HTTP
```

## Ключевые инженерные механизмы

- **Изоляция исполнения.** Тесты и агентский код запускаются в rootless Podman с флагом `--network none` под выделенным системным пользователем `devlab` с лимитами `--cpus`, `--memory`, `--cpuset-cpus` и `--pids-limit 4096`. Исполнитель взаимодействует с контейнерами исключительно через суженный sudo-скрипт `/usr/local/libexec/sa-home-devlab` (18 валидируемых подкоманд). Синхронизация файлов идёт через tar-потоки (`MEMBER_MAX_BYTES = 32 MiB`, `OUTPUT_TAIL_BYTES = 8 MiB`) с отсечением `.git`, кэшей и `secret_paths`; хостовая сверка `_reconcile` отклоняет изменения в `forbidden_paths`. Внутри персистентного Python-воркера (`agent/script.py`) перехватываются `builtins.open`/`io.open` на запись и все примитивы порождения процессов (`subprocess.Popen`, `os.system`, `os.fork`, `os.exec*`, `os.spawn*`).
- **Надёжность автономных агентов.** Цикл `AgentLoop` защищён 8 стоп-кранами (`Crane`: `RED_RUNS`, `STEPS`, `WALL`, `COST`, `TOKENS`, `PAID_FREE`, `PARK`, `REPEAT`), детектором повторов `RepeatGuard` (со схлопыванием ошибочных текстовых вызовов и стоп-краном после 6 отказов в чтении), подсказкой при длинном несохранённом обдумывании (`unsaved_thinking`) и многоступенчатым сворачиванием истории по фактическому `RequestSize` с первоочередным сворачиванием стартового блока `<task_code>` (`agent/context.py`). Приёмка работы проходит через `FinishGuard` (`agent/guard.py`): проверка границ правок, обязательных частей файлов роли (`required_text`), строгая валидация JSON-планов эпика, проверки оформления и гигиены кода **до** запуска тестов, проверка красных тестов до кода (`--collect-only`), отбор тестов с поддержкой плагинов (`agent/scoped_tests.py`), атрибуция падений на чистом базовом контейнере (`exec_on_base`), точечный перезапуск нестабильных тестов (до 5 штук; с указанием прошедших со второго раза в итоге) и дифф диагностик `ty check` относительно базы. Прогоны `devlab_test` на исполнителе также перезапускают до 5 упавших pytest-тестов без xdist (`executor/flaky.py`), а эпики закрываются только после зелёного финального прогона полного набора тестов с кругами автопочинки (`hub/epic_final.py`).
- **Строгие архитектурные границы.** Инструмент `tools/check_imports.py` по AST запрещает прямые зависимости между 5 внутренними пакетами (`hub`, `executor`, `agent`, `models`, `bot`), защищает нулевые зависимости `protocol.py` и минимальный контракт `wire.py`. Временные отступления централизованно учтены в `tools/legacy_imports.toml` с проверкой на устаревшие записи.
- **Отделение данных от кода.** Промпты агентов (`content_dir`), описания проектов `<project>.toml` (`specs_dir`), файлы правил и каталоги моделей с ключами провайдеров не хранятся в пакете и подключаются из конфигурации узла.

## Установка и подключение

Требуется Python 3.11+ и Linux с `systemd` / rootless `podman` (для узла исполнителя).

Базовые зависимости (`pyproject.toml`): `sa-home-node`, `aiohttp>=3.9`, `aiosqlite>=0.19`, `pydantic>=2.6`. Опциональные extras:

- `[bot]` — интеграция с Telegram-ботом (`sa-home-telegram`);
- `[mcp]` — SDK `mcp>=2.2,<3` для stdio-канала `sa_home_devlab.channel`;
- `[dev]` — `[bot]`, `[mcp]`, `pytest`, `pytest-asyncio`, `pytest-xdist`, `pytest-timeout`, `ruff`, `ty`.

```bash
pip install "sa-home-devlab @ git+https://github.com/sevboa/sa-home-devlab"
# С поддержкой Telegram-бота и stdio-канала MCP:
pip install "sa-home-devlab[bot,mcp] @ git+https://github.com/sevboa/sa-home-devlab"
```

Подключение плагина в `config.toml` узла `sa-home-node`:

```toml
[node]
plugins = ["devlab"]
assignments = ["devlab_hub"]   # или ["devlab_models"], ["devlab"] — по роли узла

[devlab_hub]
bind_host = "10.0.0.1"
port = 8720
data_dir = "/mnt/data/devlab"
executor_node = "worker-node"
content_dir = "/srv/content"

[devlab_models]
hub_url = "http://10.0.0.1:8720"
hub_token = "dlh_..."
port = 8721
bind_host = "10.0.0.2"

[devlab]
hub_url = "http://10.0.0.1:8720"
hub_token = "dlh_..."
specs_dir = "/srv/specs"
agent_slots = 2
```

На узлах с ролями `devlab` или `devlab_models` окружение rootless Podman, пользователь `devlab`, `subuid`/`subgid`, linger, cgroup-делегирование и sudo-обёртка настраиваются системными фиксапами ядра:

```bash
sa-home-node fix
```

Подробнее о распределении служб и схеме всех секций конфигурации см. [docs/architecture.md](docs/architecture.md) и [docs/devlab/fixups.md](docs/devlab/fixups.md).

## CLI (`nodectl devlab`)

Плагин регистрирует группу подкоманд `nodectl devlab <команда>` (`src/sa_home_devlab/ctl.py`):

| Подкоманда | Назначение |
|---|---|
| `connect` | Обменять `swarm.token` на клиентский токен хаба (`~/.config/sa-home/devlab-token`) и подключить HTTP MCP |
| `snapshot` | Упаковать текущее рабочее дерево (включая незакоммиченные правки) в ветку `test/<client>/<ts>-<sha>` на хабе |
| `wait <id>...` | Ждать терминального события, `waiting_owner` (включая `crane`), зависания (`stalled`) или приближения к лимиту (`limit`) по одному или нескольким заданиям (код `124` по таймауту) |
| `watch [id...]` | Потоково читать непрочитанные события ящика `devlab_inbox` до истечения `--timeout` |
| `reviews` | Вывести агрегированную сводку ревью по моделям (`--model`, `--since`) |
| `drain` | Запарковать исполнитель (`park`), дождаться завершения активных слотов и перезапустить службу `devlab` |
| `restore-backup [path]` | Проверить и восстановить `hub.sqlite` из резервного снимка (требует остановленного `devlab_hub`) |
| `base <name>` | Запушить локальный `--ref` (по умолчанию `HEAD`) в ветку `base/<name>` на хабе |
| `fetch <id>` | Забрать ветку `agent/<id>` с хаба в локальную ссылку `refs/devlab/agent/<id>` |
| `drop <branch>...` | Удалить ветки `base/*` и `agent/*` на хабе (ветки `agent/*` предварительно архивируются в `archive/agent/*`) |

Полный справочник флагов и кодов возврата — в [docs/devlab/ctl.md](docs/devlab/ctl.md).

## Документация

| Раздел | Описание |
|---|---|
| [docs/README.md](docs/README.md) | Оглавление документации и полная карта модулей `src/sa_home_devlab/` и `tools/` |
| [docs/architecture.md](docs/architecture.md) | Топология роя, 3 службы, матрица границ импорта, схема TOML, `ProjectSpec`, протокол и отказоустойчивость |
| [docs/devlab/hub.md](docs/devlab/hub.md) | Хаб `devlab_hub`: аутентификация, HTTP/Git API, ACL `pre-receive`, SQLite v4, очередь, активность заданий, лимиты 70 %, советчик постановки, 29 MCP-инструментов, резервные копии и `fsck` |
| [docs/devlab/epics.md](docs/devlab/epics.md) | Эпики: валидация DAG-плана с тестами плагинов, последовательное слияние в `epic/<id>`, финальный полный прогон и автопочинка, передача красных тестов, цикл `architect-answer` |
| [docs/devlab/executor.md](docs/devlab/executor.md) | Исполнитель `devlab`: `TestWorker` для тестов (с `flaky`-перезапуском) и отдельный `ask`-воркер, многослотовый `AgentWorker`, `PodmanSandbox`, образы, include-промпты, правила под `family` и тишина GPU |
| [docs/devlab/agent.md](docs/devlab/agent.md) | Среда агента: `AgentLoop`, 8 стоп-кранов, `RepeatGuard`, `<task_code>`, `RequestSize`, `FinishGuard` (проверки до тестов, `scoped_tests`, `required_text`), адаптеры вызовов и `source`/`replace_source`/`outline` |
| [docs/devlab/models.md](docs/devlab/models.md) | Шлюз моделей `devlab_models`: интроспекция токенов, `OpenAiBackend`, RPM/RPD и общая квота, `NeighborGate`/`SliceControl` |
| [docs/devlab/ctl.md](docs/devlab/ctl.md) | Справочник CLI `nodectl devlab` (все 10 подкоманд, флаги, события `wait`, форматы вывода, коды возврата) |
| [docs/devlab/hygiene.md](docs/devlab/hygiene.md) | Проверяльщик гигиены кода (`sa_home_devlab.hygiene`), правила комментариев и ворота качества репозитория |
| [docs/devlab/fixups.md](docs/devlab/fixups.md) | Системные фиксапы подготовки хоста (7 фиксапов) и модель безопасности `/usr/local/libexec/sa-home-devlab` |
| [docs/devlab/bot.md](docs/devlab/bot.md) | Интеграция с Telegram-ботом: `/jobs`, rich-карточки, `DevlabNotifier` и маршрутизация уведомлений и алертов БД/Git по подпискам бота |
| [docs/devlab/channel.md](docs/devlab/channel.md) | Stdio MCP-сервер `sa_home_devlab.channel` (`claude/channel`) и подписка на события шины ноды |
| [docs/devlab/ask.md](docs/devlab/ask.md) | Задания типа `ask` (выделенный воркер `ask/`) и советчик при постановке (`[devlab_hub.advisor]`) |

## Разработка и контроль качества

```bash
pip install -e ".[dev]"
pytest -q
ruff check src tests
python tools/check_types.py --base origin/main
python tools/check_imports.py
python -m sa_home_devlab.hygiene --public
```

Правила гигиены Python-кода в репозитории (проверяются `sa_home_devlab.hygiene`):

- обычные комментарии и докстринги в `.py`-файлах запрещены;
- допускаются только инструментальные прагмы (`# noqa`, `# type:`, `# pragma`, `# fmt:`, `# ruff:`) и нетривиальные пояснения в формате `# WHY: ...` / `# INVARIANT: ...` (не длиннее 100 символов и не более 5 на файл).

## Лицензия

PolyForm Noncommercial 1.0.0 — см. [LICENSE](LICENSE).
