# Исполнитель `devlab`

## 2027-01-02 — Передача удерживаемых заданий в heartbeat

`WorkerLoops.held_jobs`, `TestWorker.held_jobs` (`executor/worker.py`) и `AgentWorker.held_jobs` (`executor/agent_worker.py`) возвращают задания, которые воркер ведёт или держит в локальном состоянии (`jobs`, незакрытый `ExecutorState.current`, `parked` и `outbox`). `beat_forever` (`executor/app.py`) и `WorkerLoops.beat` передают объединение через `send_heartbeat` и `heartbeat_body` в поле `protocol.FIELD_HELD_JOBS`.

Служба `devlab` (`src/sa_home_devlab/executor/app.py:run_executor`) забирает задания с хаба, поддерживает локальные bare-зеркала репозиториев и выполняет прогоны тестов, одиночные запросы `ask` и многошаговых агентов в изолированных контейнерах rootless Podman.

## Модульная структура `src/sa_home_devlab/executor/`

| Модуль | Назначение |
|---|---|
| `app.py` | Точка входа `run_executor`, эксклюзивная блокировка `executor.lock`, запуск `TestWorker` для тестов, отдельного `TestWorker` для `ask` (`<work_dir>/ask`), `N` экземпляров `AgentWorker`, общего цикла `beat_forever` и `NeighborGate` |
| `worker.py` | Базовый цикл `WorkerLoops` (`heartbeat`, `poll`, `claim`) и `TestWorker` с фильтром `kinds`, перезапуском нестабильных pytest-тестов и восстановлением осиротевших прогонов |
| `flaky.py` | `rerun_plan`, `merge`, `MergedRun`, `RERUN_HEADER` — перезапуск до `MAX_RERUN_FAILURES = 5` упавших pytest-тестов без xdist и выделение прошедших со второго раза в `flaky` и `summary.flaky` |
| `ask.py` | `AskRunner` — выполнение заданий `ask` одним вызовом шлюза без git и контейнера |
| `report.py` | Разбор результатов тестов: приоритетно JUnit XML (`.devlab-junit.xml`), fallback на текстовый вывод pytest (`MAX_FAILURES = 50`, `TAIL_BYTES = 4096`) |
| `agent_worker.py` | `AgentWorker` и `AgentSettings` — жизненный цикл агентских заданий, парковка при вопросах/перезапуске, передача `<task_code>`, `on_segment` и выгрузка `steps.jsonl` |
| `agent_state.py` | `SlotRegistry`, модели `AgentState`, `ParkedEntry`, `Outbox`, `OutboxItem`, `JobRun`, `AgentStateStore` и `SpendBook` |
| `agent_job_setup.py` | Подготовка запуска агента: строгая проверка профиля (`profile_of`), проверка модели (`check_model`), выбор адаптера (`effective_call_adapter`), `limits_for`, baseline, `prepare_review_diff`, чтение промптов через `read_with_parts` и вариантов правил `<имя>.<family>.md` |
| `prompt_parts.py` | `read_with_parts`, `PromptIncludeLoop` — рекурсивная подстановка `<!-- include: <path> -->` в файлах промптов ролей |
| `agent_finish.py` | `JobFinisher` — завершение (`repo.finish`), парковка (`_park`, `_park_for_restart`), возврат в очередь (`MSG_REQUEUE`), отмена (`abandon`) и ретраи git/HTTP |
| `agent_hub_link.py` | `AgentHubLink` — персистентная очередь исходящих `Outbox`, `poll_once`, отмена закрытых на хабе заданий (`denied_as_final`), загрузка `steps.jsonl` |
| `agent_sandbox.py` | `PodmanSandbox` и `podman_sandbox_factory` — файловая и процессная песочница агента, tar-синхронизация, `exec_on_base`, хостовая сверка `_reconcile` |
| `podman.py` | `PodmanTestRunner` — конвейер выполнения тестовых заданий (`sync-in` → `ensure_image` → `create` → `exec` → `sync-out` JUnit → отложенная очистка) |
| `wrapper.py` | `WrapperClient` — вызов `/usr/local/libexec/sa-home-devlab` через `sudo -n -u <user>`, учёт пауз `NeighborGate`, таймауты и `interrupt` |
| `image.py` | `ImageRecipe`, генерация `Containerfile`, content-addressed тег `devlab/t<sha256[:24]>` (с исключением `[project].version` из `pyproject.toml`) и сборка `ensure_image` |
| `mirror.py` | `ProjectMirror` и `GitRunner` — локальные bare-зеркала, `fetch`, `resolve`, `diff_refs`, `read_file`, `export` (`git archive`), `delete_branch` |
| `runner.py` | Протокол `TestRunner` и структуры `RunRequest`, `RunResult`, константа `JUNIT_FILE = ".devlab-junit.xml"` |
| `spec.py` | Парсер `ProjectSpec` (`TestSection`, `AgentSection`, `HygieneSection`, `ResourceSpec`), загрузка из `specs_dir/<project>.toml` или `.devlab.toml` |
| `hub.py` | HTTP-клиент `ExecutorHub` (наследник `HubHttp`), возвращающий `Job` и `Message` из `src/sa_home_devlab/wire.py`, исключение `HubRequestError` |
| `routing.py` | `CatalogEntry`, `ModelPassport` (включая `family`), `resolve_passport`, `ModelCatalog` (TTL 15 с), `SilenceWatch`, `FailoverChat`, `GatewayModels`, `price_reply` |
| `external_runtime.py` | `ExternalRuntime`, `enabled_externals` — жизненный цикл прокси, `ExternalLedger`, мониторов квоты и запуск заданий `kind=external` через `ExternalAgentLoop` и `AgyAgent` |
| `external_quota.py` | `ExternalQuotaMonitor`, `JobQuotaTracker`, `QuotaStatus`, `parse_usage_buckets` — опрос `usage --json`, пороги остатков, суточный/задачный расход в % недели, `quota_unlocked` и поля лимитов heartbeat |
| `external_ledger.py` | `ExternalLedger`, `DailyQuotaRecord`, `JobUsageRecord` — SQLite-журнал `external_ledger.sqlite` на `sa_home_node.db.Database` с таблицами `daily_quota` и `job_usage` |
| `external_proxy.py` | `ExternalConnectProxy` — хостовый allowlist CONNECT-прокси на unix-сокете (только порт 443, точные имена `proxy_allow_hosts`, отказ на не глобальные IP) |
| `external_relay.py` | Автономный stdlib-посредник внутри контейнера CLI: слушает `127.0.0.1`, задаёт `HTTPS_PROXY`, пересылает байты в unix-сокет прокси и пробрасывает `SIGTERM` |
| `silence_relay.py` | `SilenceRelay` — передача статуса тишины GPU и `local_demand` на опциональный внешний HTTP-переключатель (`switch_url`) |
| `state_io.py` | Атомарное чтение/запись Pydantic-моделей (`load_model`, `save_model` поверх `atomic_write_text`) |
| `sweep.py` | `sweep_orphans` — очистка осиротевших каталогов в `jobs/` и `agent/` и синхронная уборка контейнеров через `wrapper.sweep` |
| `service.py` | Proto-сервис `ExecutorService` (`describe`, `get_state`, действие `park`) |
| `busy.py` | `BusyTracker` — расчёт `busy()` и `working()` с учётом активных слотов, очереди, удержания после вопроса (`owner_wait_s`), `outbox` и парковки |
| `park.py` | Dataclass `ParkMode(active: bool = False)` |

> Структуры `Job` и `Message`, которыми обменивается `ExecutorHub`, определены в `src/sa_home_devlab/wire.py` (а не в `hub/queue.py`).

## Многослотовая архитектура и `SlotRegistry`

`run_executor` запускает **два** экземпляра `TestWorker` — тестовый (`kinds=(JOB_KIND_TEST,)` в `<work_dir>`) и выделенный воркер вопросов (`kinds=(JOB_KIND_ASK,)` в `<work_dir>/ask`, чтобы задания `ask` и советчик постановки не ждали завершения долгих прогонов тестов) — и от `1` до `4` воркеров `AgentWorker`. Все воркеры участвуют в общем цикле `beat_forever`.

- Специализация слотов задаётся списком `devlab.agent_slot_models` (значения `"any"`, `"local"`, `"remote"`, `"external"`). Если список пуст, создаётся `devlab.agent_slots` слотов типа `"any"`.
- Разрешается только `CONNECT` на порт `443` для точных FQDN из `proxy_allow_hosts` (без `*` и поддоменов) с проверкой, что имя разрешилось в глобальный IP.
- Поле `home_dir` в `[devlab.external.<логин>]` не задаётся: путь `$HOME/cli-homes/<логин>` вычисляет обёртка, а внутри контейнера дом всегда `/home/agent`.

### Изоляция внешнего CLI и порядок входа

- **Обёртка и контейнер (`cli-run`, `cli-query`, `cli-login`, `cli-stop`):** запускают образ `devlab/<тег>` с `--network none`, `--read-only`, `--tmpfs /tmp`, `--cap-drop all`, `--security-opt no-new-privileges`, томом `$HOME/cli-homes/<логин>:/home/agent` и каталогом сокета прокси `:ro` (`cli-run` дополнительно монтирует `$WORK/<id>:/work`). Аргументы CLI передаются через `"$@"`, настройки уходят JSON-строкой в `--settings`. `pause` не трогает `devcli-*`, а `sweep` удаляет осиротевшие `devcli-*`.
- **Образ и сеть:** `image.cli_containerfile` формирует `Containerfile` на базе `python:3.13.5-slim` с бинарником CLI и `external_relay.py` в `ENTRYPOINT`; сборка идёт через `sync-in` и `build`. Внутри контейнера `external_relay.py` поднимает локальный порт на `127.0.0.1`, ставит `HTTPS_PROXY` и пересылает байты в unix-сокет хостового `ExternalConnectProxy` (`<work_dir>/proxy/external.sock`, права каталога `0711`), который пропускает только `CONNECT` на порт `443` для точных хостов из `proxy_allow_hosts` (отклоняя LAN, loopback, link-local и CGNAT до установки соединения).
- **Выполнение внешнего задания (`ExternalRuntime` + `ExternalAgentLoop`):** создаётся в `run_executor` только при наличии включённых логинов `[devlab.external.<логин>]`; без них прокси, `ExternalLedger` и фоновый опрос не поднимаются, а heartbeat остаётся прежним. Порядок хода: `push_changes()` (сброс устаревшей копии в контейнер) → `cli-run` (`devcli-<id>`) с периодическим `pull_changes()` + `on_change` во время хода (не чаще раза в 60 с) → остановка CLI → `settle_changes()` (проверка путей через `write_denial`, откат запрещённых правок в `$WORK/<id>` через `refresh` и возврат причин агенту) → `on_change` → `DEVLAB_DELETE` → `FinishGuard`. Опрос `cli-query usage --json` идёт на старте, раз в `quota_poll_s`, а также до и сразу после каждого задания; модели без свежего опроса (старше `2 * quota_poll_s`) публикуются в heartbeat с `quota_ok = false`, расход пишется в `external_ledger.sqlite` во всех исходах.
- **Порядок входа (первичная настройка):**
  1. Собрать образ CLI (`sync-in` + `build` по `cli_containerfile`) с тегом из `[a-z0-9-]`.
  2. Убедиться, что запущен хостовый `ExternalConnectProxy` (его unix-сокет лежит в каталоге прокси).
  3. Выполнить интерактивный вход: `sudo -n -u devlab /usr/local/libexec/sa-home-devlab cli-login <логин> <тег>` — обёртка создаст `$HOME/cli-homes/<логин>` с правами `0700` и сохранит сессию в `/home/agent`.
- Учёт квоты и расхода внешних аккаунтов (`external_quota.py`, `external_ledger.py`): `ExternalQuotaMonitor` опрашивает `usage --json` для заданной `quota_group`, переводит доли `0..1` в проценты в одном месте, накапливает падения недельного остатка за местные сутки в `daily_quota` (от наименьшего виденного остатка: сервис отвечает с опозданием и из устаревших копий, поэтому рост до `RESET_RISE_PCT` не меняет счёт, а больший считается сбросом недели; остаток выше 100 % считается полным; перезапуск счёт не теряет; падения в первые `LATE_USAGE_WINDOW_S` секунд после задания дописываются ему в `job_usage`) и формирует `limits` для heartbeat; `quota_unlocked` из ответа heartbeat снимает только суточный предел, а `active_limit_check` останавливает и уже начатое задание при исчерпании предела задания (`max_job_weekly_pct`), суточного предела (`max_daily_weekly_pct`, пока не снят `quota_unlock`) или падении остатков ниже `quota_min_5h`/`quota_min_weekly` (сбой опроса кран не включает). После ответа владельца на стоп-кран предела задания заданию выдаётся ещё один предел `max_job_weekly_pct`, а в `external_ledger.sqlite` сохраняется полный суммарный расход.
- Слот `0` использует основной `work_dir` (`<root>/executor`), слоты `1..3` — изолированные подкаталоги `<work_dir>/agent-1`, `agent-2`, `agent-3` со своими `agent-state.json` и `agent-outbox.json`.
- Лимиты контейнера делятся поровну между слотами: CPU = `agent_cpus / N`, память = `split_memory(agent_memory, N)` с порогом не ниже `MIN_SLOT_MEMORY_MB = 2048m`.
- Все слоты разделяют один экземпляр `SlotRegistry` (`executor/agent_state.py`):
  - `claim(...)` сериализует запросы к `/api/claim` и передаёт хабу список `busy_bases` (активно занятых `base_branch`), не допуская одновременной работы двух слотов поверх одной базовой ветки;
  - блокировка `slots.heavy` сериализует финальные тяжёлые прогоны тестов и проверок в `FinishGuard.verify_green`, чтобы слоты не душили друг друга по CPU/RAM.

## Конвейеры `TestWorker` и `AgentWorker`

### `TestWorker` (`worker.py` + `flaky.py`)

Экземпляры `TestWorker` разделены по параметру `kinds`:

- **Воркер `ask` (`kinds=(JOB_KIND_ASK,)`, каталог `<work_dir>/ask`):** вызывает `AskRunner.complete` напрямую, минуя `ProjectMirror` и контейнер (подробнее: [ask.md](ask.md)).
- **Тестовый воркер (`kinds=(JOB_KIND_TEST,)`):** обновляет зеркало `mirrors/<project>.git`, резолвит `ref`, загружает `ProjectSpec`, экспортирует дерево в `jobs/<job_id>`, при обнаружении `pytest` в первых трёх токенах команды дописывает `--junitxml=.devlab-junit.xml` и запускает `PodmanTestRunner.run`.
- **Перезапуск нестабильных тестов (`executor/flaky.py`):** после красного прогона pytest `rerun_plan` проверяет условия перезапуска — команда pytest, ненулевой код, без таймаута и остановки, `summary.errors == 0`, `0 < summary.failed <= MAX_RERUN_FAILURES` (`5`) и число ID из строк `FAILED <путь>::<тест>` (`agent/sandbox.failed_test_ids`) совпадает с `summary.failed`. При соблюдении условий junit первого прогона считывается заранее и удаляется, а упавшие ID запускаются повторно одной командой без xdist (`without_xdist`) в том же рабочем каталоге.
  - Функция `merge` признаёт второй прогон доказательством (`_usable_rerun_report`) только если `exit_code in {0, 1}`, нет таймаута, `passed + failed == len(rerun_ids)`, `errors == 0` и `skipped == 0`; иначе (как и при исключении runner) остаётся первый результат с `flaky: []`.
  - Имена junit и строк `FAILED` сопоставляются нормализацией `test_key`. Прошедшие со второго раза попадают в `flaky` (полным именем из строки `FAILED`), `summary.flaky` присутствует всегда (`passed` увеличивается, `failed` уменьшается), а `exit_code` становится `0`, если упавших дважды не осталось. В `output.log` дописываются заголовок `RERUN_HEADER` и вывод второго прогона; `junit.xml` содержит первый прогон.
- После прогона воркер выгружает `output.log` (и `junit.xml`, если создан) через `PUT /api/log`, публикует `MSG_TEST_DONE` (с полями `summary`, `failures`, `flaky`, `tail`) и удаляет временную ветку `test/*` на хабе.
- Если исполнитель был перезапущен во время прогона, `TestWorker.recover()` на старте находит `state.json.current`, пытается вернуть задание в очередь (`MSG_REQUEUE`), а при отказе переводит его в `MSG_FAILED` и удаляет временную ветку.

### `AgentWorker` (`agent_worker.py` + `agent_job_setup.py` + `prompt_parts.py` + `agent_finish.py`)

1. **Подготовка (`_execute` / `agent_job_setup.py`):**
   - Проверяет профиль (`profile_of`): задание с именем профиля, отсутствующим в `[devlab.agent_profiles]` (кроме `executor` по умолчанию), немедленно завершается отказом (`UNKNOWN_PROFILE_REASON`), не запускаясь без роли.
   - Читает файлы `prompt_file`, `intro_file` и `reminder_file` при старте каждого задания (без рестарта службы) через `prompt_parts.py:read_with_parts`: отдельная строка `<!-- include: ../common/steps.md -->` рекурсивно подставляет файл относительно текущего; отсутствие файла или цикл включений (`PromptIncludeLoop`) отклоняют старт задания с именем файла.
   - Открывает `AgentRepo` (рабочая копия `agent/<id>/work`, git-каталог `agent/<id>/git`, ветка `wip/<id>`; при ушедшей вперёд базе вливает её в работу через `_take_base_updates`).
   - Загружает `ProjectSpec`, проверяет доступность модели и `allow_remote_models` (`check_model`), проверяет наличие файлов `prompt_set` для не-`code_mode`, разрешает `ModelPassport` (`resolve_passport`, включая `family`) и выбирает `CallAdapter` (`effective_call_adapter`: для не-`code_mode` всегда `tool`, иначе приоритет `profile.call_adapter` → не-дефолтный `passport.call_adapter` → устаревший `profile.protocol` → `tool`).
   - Читает правила проекта (`read_rules`): если у модели задано `family`, для каждого файла из `[agent].rules` сначала ищется вариант `<имя>.<family>.md`, а при его отсутствии — общий файл.
   - Предупреждает через `MSG_STEP_DONE`, если `secret_paths` скрывают файлы, отслеживаемые в git базы (`_warn_closed_tracked`).
   - Готовит чистую базовую копию `agent/<id>/base`, хэш-снимок `baseline` для `FinishGuard` и `exec_on_base`, а также собирает начальный блок кода `<task_code>` (`agent/task_code.py:task_code_section`) и передаёт `answers_question` (`PARAM_ARCHITECT_ANSWERS` → право на `order_test`) и `required_text` профиля в `AgentSpec`.
   - Если у задания задан `compare_ref`, `prepare_review_diff` записывает унифицированный дифф `compare_ref...<base>` в `plans/review/<job_id>.diff` одновременно в `work` и `base`, добавляет путь в `info/exclude` (чтобы дифф не попал в коммит) и в `free_reads`.
   - Вычисляет контекстное окно (`window_tokens`: 90 % контекста модели из каталога, для локальных моделей ограничено сверху `agent_context_tokens`) и лимиты (`limits_for`, умножая `max_cost_usd` и `max_tokens` на `1 + spend.extensions`).
2. **Выполнение и живой статус:**
   - Запускает `AgentLoop` (передавая `on_segment = spend.set_segment`) и фоновую выгрузку `steps.jsonl` каждые 60 с. Журнал прошлого круга хаб сохраняет рядом как `steps.<номер>.jsonl` (`joblogs.save`).
   - Общий цикл `beat_forever` каждые `heartbeat_interval_s` (30 с) отправляет на хаб активные `jobs`, счётчик ответов модели `progress` и словарь `live` (`model_steps`, `tokens`, `segment_tokens`, `segment_steps`, `max_steps`, `max_tokens`, `reasoning_tokens`, `context_tokens`, `context_limit`, `folds`, `phase`).
3. **Завершение и парковка (`JobFinisher`):**
   - `FINISHED` — удаляет заметки, сквошит `wip/<id>` в `agent/<id>` (`repo.finish`), удаляет `wip/<id>`, шлёт `MSG_DONE`.
   - `ASKED` — сохраняет `dialog.json`, останавливает контейнер (но не удаляет его, сохраняя в `_parked_sandboxes`), сбрасывает `wip/<id>` на хаб. Если сработал стоп-кран `COST` или `TOKENS`, вызывает `spend.extend()` для выдачи следующего отрезка при продолжении. При `Crane.PARK` паркует задание с флагом `parked_for_restart = True` без уведомления владельца; иначе шлёт `MSG_QUESTION` и регистрирует удержание в `BusyTracker`.
   - `MODEL_FAILED` — сбрасывает `wip/<id>` и отправляет `MSG_REQUEUE`.
   - `CONTEXT_OVERFLOW` / `STUCK` / исключение / `MSG_STOP` — закрывает ветку через `repo.abandon` (сохраняя `wip/<id>` для диагностики) и отправляет `MSG_FAILED` или `MSG_STOPPED`.
   - При отмене задачи в момент останова службы (`CancelledError` без `MSG_STOP`) делает `repo.flush()`, сохраняя прогресс на хабе.

## Безопасность, песочница Podman и образы

### Изоляция `PodmanSandbox` (`agent_sandbox.py`) и `WrapperClient` (`wrapper.py`)

- Контейнер создаётся через `/usr/local/libexec/sa-home-devlab create` с флагами `--network none`, `--pids-limit 4096`, `--cpus`, `--memory`, `--cpuset-cpus` и монтированием только рабочего каталога задания `$HOME/work/<id>:/work` под непривилегированным пользователем `devlab`.
- **Tar-синхронизация:** передача дерева в контейнер (`sync-in`, `refresh`) и обратно (`sync-out`) идёт по stdin/stdout. При извлечении (`extract_files`) пропускаются не-файлы и файлы крупнее `MEMBER_MAX_BYTES = 32 MiB`; хвост вывода команд ограничен `OUTPUT_TAIL_BYTES = 8 MiB`.
- **Фильтрация секретов и запрещённых путей:** при отправке в контейнер `_is_foreign` исключает `.git`, кэши (`IGNORED_DIRS`), `.devlab-junit.xml` и все пути из `secret_paths` (секреты физически не попадают внутрь контейнера). После каждого `exec` и перед каждым хостовым вызовом `PipeSession` выполняется `sync-out` и хостовая сверка `_reconcile`: любые изменения или удаления файлов из `forbidden_paths` игнорируются на хосте, а контейнер помечается `_stale = True` и перед следующим шагом перезаписывается эталонным состоянием через `refresh`.
- **Таймауты с учётом `NeighborGate`:** `WrapperClient.exec` и `session_request` измеряют только незамороженное время (`spent = now - started - (frozen_total - frozen_before)`). Внутрь `timeout` контейнера передаётся страховочный потолок `exec_backstop = limit * 2 + 30`. При истечении лимита вызывается подкоманда `interrupt` (`kill -TERM -1; sleep 2; kill -KILL -1`), после чего при таймауте контейнер удаляется (`_lost = True`) и пересоздаётся на следующем шаге.

### Content-addressed образы (`image.py`)

`ImageRecipe` собирает `Containerfile` (`FROM <image>`, `ENV`, `COPY` только перечисленных `setup_files`, `RUN sh -c <setup>`, `WORKDIR /work`) и вычисляет детерминированный тег `devlab/t<sha256[:24]>` от версии формата, текста `Containerfile` и отпечатков всех `setup_files` (`_setup_fingerprint`). Для файла `pyproject.toml` функция `_without_project_version` удаляет поле `[project].version` перед хэшированием (при ошибке парсинга TOML берётся исходное содержимое), поэтому релизное повышение версии проекта не вызывает пересборку тестового образа. Если тег уже есть в `podman images`, сборка пропускается; иначе запускается `wrapper build` с выводом во временный файл (хвост до 8 КБ при ошибке) и таймаутом `build_timeout_s`.

## Маршрутизация моделей и ретрансляция тишины GPU

- **`ModelCatalog` (`routing.py`):** кэширует ответ `/api/catalog` на 15 с (`CATALOG_TTL_S`), автоматически исключает записи с исчерпанными лимитами (`rpd_left == 0` или `provider_left == 0`) и фильтрует по типу слота (`any`/`local`/`remote`).
- **`resolve_passport`:** при наличии нескольких шлюзов для одной модели выбирает паспорт с лексикографически минимальным именем шлюза.
- **`FailoverChat`:** до `ROUTE_ROUNDS = 6` раундов с экспоненциальной паузой (`5 → 10 → 20 → 40 → 60 с`) и привязкой к последнему успешному шлюзу (`_preferred`). При активной тишине GPU `SilenceWatch` немедленно отменяет активные локальные запросы и переводит цикл в ожидание (`SILENCE_WAIT_S = 60 с`), выставляя на хабе фазу `PHASE_MODEL_WAIT` (пауза учёта `active_s`). `price_reply` рассчитывает стоимость по тарифу каталога, если провайдер не вернул `cost`, и помечает `paid_free = True`, если бесплатная модель вернула ненулевую цену.
- **`SilenceRelay` (`silence_relay.py`):** если задан `devlab.switch_url`, после каждого heartbeat отправляет `{silence, main_demand}` на `POST <switch_url>/v1/silence`. Если тишина со стороны хаба снята (`null`), а ранее исполнитель не выставлял собственную тишину, он предварительно опрашивает `GET <switch_url>/v1/switch/status`, чтобы не затереть ручную тишину, установленную на внешнем переключателе напрямую.

## Парковка и уборка (`ExecutorService`, `BusyTracker`, `sweep_orphans`)

Proto-действие `park` (`ExecutorService.run_command`) устанавливает `ParkMode.active = True` и `BusyTracker.set_parked(True)`:

- воркеры прекращают брать новые задания;
- активный `AgentLoop` на ближайшей границе шага срабатывает по `Crane.PARK`, сохраняет `dialog.json`, делает коммит-веху на `wip/<id>` и освобождает слот (`parked_for_restart = True`);
- `BusyTracker.busy()` после парковки игнорирует очередь и удержание по `owner_wait_s` и возвращает `False`, как только завершаются бегущие задания и опустошается `Outbox`. Это используется командой `nodectl devlab drain` для безопасного перезапуска исполнителя.

Функция `sweep_orphans` (`sweep.py`) удаляет осиротевшие каталоги заданий (кроме перечисленных в `keep`; каталог `agent/` чистится только при наличии `agent-state.json`, чтобы защититься от потери состояния) и вызывает `wrapper.sweep(keep)` для очистки лишних контейнеров и образов.
