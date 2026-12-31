# Документация `sa-home-devlab`

Инженерный справочник плагина `sa-home-devlab` для [sa-home-node](https://github.com/sevboa/sa-home-node).

## Оглавление

| Документ | Содержание |
|---|---|
| [architecture.md](architecture.md) | Топология системы, регистрация `PLUGIN` и 3 службы, матрица границ пакетов, полная схема конфигурации TOML, `ProjectSpec`, контракты `protocol.py`/`wire.py` и гарантии сохранности данных |
| [devlab/hub.md](devlab/hub.md) | Хаб `devlab_hub`: аутентификация, HTTP/Git API, ACL хука `pre-receive`, схема SQLite v4, приоритетная очередь, активность заданий, предупреждения о лимите 70 %, советчик постановки, 29 инструментов MCP, подписки Open WebUI, тишина GPU, будильник и резервные копии |
| [devlab/epics.md](devlab/epics.md) | Эпики: проверка DAG-плана (включая тесты плагинов), последовательная сборка в ветку `epic/<id>`, финальный прогон тестов с автопочинкой, передача красных тестов тестера, блокировка `locked_paths`, повторы и цикл эскалации `architect-answer` |
| [devlab/executor.md](devlab/executor.md) | Исполнитель `devlab`: `TestWorker` для тестов (с `flaky`-перезапуском) и отдельный `ask`-воркер, многослотовый `AgentWorker`, реестр слотов `SlotRegistry`, песочница `PodmanSandbox`, образы, include-промпты, правила под семейство модели и тишина GPU |
| [devlab/agent.md](devlab/agent.md) | Среда агента: `AgentLoop`, 8 стоп-кранов `Crane`, `RepeatGuard`, `unsaved_thinking`, блок `<task_code>`, сворачивание по `RequestSize`, `FinishGuard` (проверки до тестов, `scoped_tests`, `required_text`), адаптеры вызова, персистентный script-воркер (`source`/`replace_source`/`outline`) и AST-граф кода |
| [devlab/models.md](devlab/models.md) | Шлюз моделей `devlab_models`: HTTP API, интроспекция токенов через хаб, `OpenAiBackend`, лимиты RPM/RPD и общая квота, `UsageSniffer`, `NeighborGate` и `SliceControl` |
| [devlab/ctl.md](devlab/ctl.md) | Справочник CLI `nodectl devlab`: все 10 подкоманд, аргументы, события `wait` (`crane`, `stalled`, `limit`), форматы JSON/текста и коды возврата |
| [devlab/hygiene.md](devlab/hygiene.md) | Проверяльщик гигиены `sa_home_devlab.hygiene`, коды нарушений, дифф с базой, секция `[hygiene]` и локальные ворота качества |
| [devlab/fixups.md](devlab/fixups.md) | 7 системных фиксапов подготовки узла исполнителя, настройки cgroup/systemd и модель безопасности обёртки `/usr/local/libexec/sa-home-devlab` |
| [devlab/bot.md](devlab/bot.md) | Telegram-интеграция (`[bot]`): команда `/jobs`, rich-карточки, `DevlabNotifier`, `hub_call.py` и подписочная маршрутизация уведомлений и алертов БД/Git |
| [devlab/channel.md](devlab/channel.md) | Stdio MCP-сервер `sa_home_devlab.channel` (`claude/channel`), подключение к шине ноды и фильтрация событий |
| [devlab/ask.md](devlab/ask.md) | Задания `ask` (выделенный воркер `ask/`) и советчик при постановке (`[devlab_hub.advisor]`) |

Связанная документация экосистемы:

- [Архитектура `sa-home-node`](https://github.com/sevboa/sa-home-node/blob/main/docs/architecture.md)
- [Система плагинов `sa-home-node`](https://github.com/sevboa/sa-home-node/blob/main/docs/plugins.md)
- [Протокол шины `sa-home-node`](https://github.com/sevboa/sa-home-node/blob/main/docs/protocol.md)
- [Telegram-бот `sa-home-telegram`](https://github.com/sevboa/sa-home-telegram/blob/main/docs/bot.md)

## Карта пакетов и модулей

### Корневой пакет `src/sa_home_devlab/`

| Файл | Назначение |
|---|---|
| `__init__.py` | Объект `PLUGIN` (регистрация служб `devlab_hub`, `devlab_models`, `devlab`, секций конфига, бота и CLI) |
| `protocol.py` | Константы протокола, статусы и переходы заданий, имена действий, инструментов MCP, веток, заголовков и событий (нулевые зависимости от ядра и плагина) |
| `wire.py` | Иммутабельные структуры передачи `Job` и `Message`, `wire_job`, расчёт `closed_active_seconds` (зависит только от `protocol.py`) |
| `config.py` | Pydantic-схемы `DevlabConfig`, `DevlabProfileConfig`, `DevlabAdvisorConfig`, `DevlabHubConfig`, `DevlabModelsConfig`, `DevlabModelConfig`, `DevlabNotifyConfig` |
| `address.py` | Выбор адреса прослушивания служб по `bind_host` или `address_command` |
| `hubhttp.py` | Базовый HTTP-клиент хаба `HubHttp` (Bearer-аутентификация, `heartbeat`) |
| `git_mirror.py` | Протоколы `Mirror`, `GitCommandRunner` и исключение `GitError` |
| `silence.py` | Состояние тишины GPU `SilenceState`, сервис `SilenceService`, валидация `silence_period` и представление `silence_view` |
| `sqlite_backup.py` | Межпроцессная блокировка `HubLock` (`hub.lock`), верификация `PRAGMA quick_check`, резервные копии `create_sqlite_backup` и восстановление `restore_sqlite_backup` |
| `ctl.py` | Точка входа `CTL_COMMANDS` для `nodectl devlab` (диспетчеризация 10 подкоманд) |
| `connect.py` | Подкоманда `connect`: обмен `swarm.token` на клиентский токен хаба и регистрация MCP |
| `snapshot.py` | Подкоманды `snapshot`, `wait`, `watch`, `reviews`, `base`, `fetch`, `drop` и JSON-RPC вызовы MCP |
| `drain.py` | Логика подкоманды `drain`: парковка исполнителя, ожидание освобождения и рестарт |
| `reviews.py` | Агрегация и табличное форматирование статистики ревью по моделям (`summarize`, `format_summary`) |
| `channel.py` | Stdio MCP-сервер `ChannelMcpServer` и фильтр событий шины `ChannelServer` |
| `limit_watch.py` | Расчёт порога 70 % лимита отрезка (`steps`, `tokens`): `near`, `crossed`, `used_and_max`, `bus_text`, `detail_text` |
| `neighbor.py` | Реэкспорт `NeighborGate`, `start_following`, `stop_following` |
| `task_template.py` | Сборка секции требований к шаблону `task.md` (`architect_section`), реэкспорт `check_files_of` и `sources_of` |
| `usage.py` | Извлечение `reasoning_tokens` и `usage_cost` из ответа провайдера |

### Хаб `src/sa_home_devlab/hub/`

| Модули | Назначение |
|---|---|
| `app.py` | Жизненный цикл службы `run_hub`, сборка `build_hub_app`, фоновые циклы (`purge_loop`, `stall_loop`, `wake_loop`, `fsck_loop`, `backup_loop`), оповещение о повреждении БД/Git |
| `http.py`, `connect_http.py`, `executor_api.py`, `git_http.py` | HTTP-middleware (Bearer + IP узла роя + ограничение токенов со списком инструментов), `/health`, `/connect`, `/api/*` и CGI-шлюз `git http-backend` (`/git/<project>.git/...`) |
| `nodes.py` | Справочник IP-адресов узлов роя `NodeDirectory` / `SwarmNodes` (TTL 30 с) и обратное отображение `node_at` |
| `store.py`, `schema.py`, `backup.py` | Хранилище `HubStore`, миграции SQLite v4 (`schema.py`: v2 `watch_subscriptions`, v3 финальный прогон эпиков, v4 `task_advices`), обёртка фоновых бэкапов `backup.py` |
| `repos.py`, `refpolicy.py`, `joblogs.py`, `tests_layout.py` | Управление bare-репозиториями (`core.fsync`, `fsck_all`, слияние `merge_branch`, `refresh_hooks`, `is_ancestor`), политика веток `pre-receive`, потоковое хранение логов, определение путей тестов корня и плагинов (`in_tests_dir`) |
| `queue.py`, `queue_dispatch.py`, `queue_jobs.py`, `queue_events.py`, `queue_inbox.py`, `queue_lookup.py`, `queue_observe.py`, `queue_projects.py`, `queue_reviews.py`, `queue_rows.py`, `queue_transactions.py`, `job_activity.py`, `transitions.py`, `errors.py` | Модульная очередь `HubQueue`: постановка, приоритетная выдача, зависимости, `bench_windows`, fallback-модели, автоповторы, цикл автофикса, ящик сообщений, ревью, наблюдение за застоем/лимитами 70 %, вычисление `activity`/`idle_s` и таблица переходов статусов |
| `epics.py`, `epic_plan.py`, `epic_reactions.py`, `epic_final.py` | Оркестратор эпиков `HubEpics`, валидация DAG-плана (`check_plan`, `open_returned_test`), чистый автомат реакций `decide`, финальный полный прогон тестов и задачи починки (`judge`, `fix_task_text`) |
| `task_advisor.py`, `task_advices.py`, `mcp_advice.py` | Советчик при постановке (`TaskAdvisor`, `[devlab_hub.advisor]`), журнал советов в SQLite (`TaskAdvices`) и протокол `advice_id`/`advice_reply` для MCP |
| `mcp_http.py`, `mcp_tools.py`, `mcp_core.py`, `mcp_jobs.py`, `mcp_epics.py`, `mcp_inbox.py`, `mcp_repos.py`, `mcp_limits.py`, `mcp_texts.py`, `mcp_views.py`, `tool_texts.py`, `task_parts.py`, `poll_memory.py` | JSON-RPC 2.0 MCP-сервер, реестр 29 инструментов и 2 ресурсов, локализация (`resources/tools.{en,ru}.toml`), защита от частых опросов `PollMemory` (с `peek=true` и `running_note`) |
| `watch.py`, `watch_push.py`, `webui.py` | Подписки чатов Open WebUI (`watch_subscriptions`), неблокирующая доставка статусов, предупреждений о лимите, ревью и завершения эпиков |
| `service.py`, `waker.py` | Proto-сервис `HubService` (9 действий роя) и будильник спящего узла исполнителя `ExecutorWaker` |

### Исполнитель `src/sa_home_devlab/executor/`

| Модули | Назначение |
|---|---|
| `app.py`, `service.py`, `busy.py`, `park.py` | Точка входа `run_executor`, замок `executor.lock`, запуск `TestWorker` для тестов и отдельного `TestWorker` для `ask` (`ask/`), Proto-сервис `ExecutorService` (`park`), трекер занятости `BusyTracker` |
| `worker.py`, `ask.py`, `report.py`, `flaky.py` | Базовый цикл `WorkerLoops`, `TestWorker` с параметром `kinds`, `AskRunner`, парсер отчётов JUnit XML / pytest, перезапуск до 5 упавших pytest-тестов без xdist и объединение `flaky` |
| `agent_worker.py`, `agent_state.py`, `agent_job_setup.py`, `agent_finish.py`, `agent_hub_link.py`, `prompt_parts.py`, `state_io.py` | Многослотовый `AgentWorker`, реестр слотов `SlotRegistry`, персистентное состояние (`agent-state.json`, `agent-outbox.json`), `SpendBook`, подготовка задания (проверка профиля, `<!-- include: ... -->` в `prompt_parts.py`, правила под `family`), завершение/парковка и надёжная доставка сообщений |
| `agent_sandbox.py`, `podman.py`, `wrapper.py`, `image.py`, `runner.py`, `sweep.py` | `PodmanSandbox`, `PodmanTestRunner`, клиент sudo-обёртки `WrapperClient` с учётом пауз `NeighborGate`, сборка content-addressed образов `devlab/t<sha>` (без пересборки при смене версии `pyproject.toml`), уборка осиротевших контейнеров `sweep_orphans` |
| `mirror.py`, `spec.py`, `hub.py`, `routing.py`, `silence_relay.py` | Bare-зеркало `ProjectMirror`, парсер `ProjectSpec` (`specs_dir` / `.devlab.toml`), HTTP-клиент `ExecutorHub`, `ModelCatalog`/`FailoverChat`/`SilenceWatch`, ретранслятор тишины GPU `SilenceRelay` |

### Агент `src/sa_home_devlab/agent/`

| Модули | Назначение |
|---|---|
| `loop.py`, `loop_state.py`, `loop_cranes.py`, `loop_finish.py`, `loop_trace.py`, `trace.py`, `unsaved_thinking.py` | Цикл `AgentLoop`, 8 стоп-кранов `Crane`, `RepeatGuard` (включая `collapse_text_calls` и 6 отказов в чтении), подсказка несохранённого обдумывания, приёмщик финиша и шагов `Finisher` (с `FLAKY_PASSED`), трасса `steps.jsonl` |
| `guard.py`, `scoped_tests.py`, `pytest_failures.py` | `FinishGuard` (проверки и гигиена до тестов, `required_text`, строгая проверка планов, атрибуция вины, `flaky`, дифф `ty`), отбор тестов с поддержкой плагинов `select_scoped_tests`, единая группировка падений pytest `failure_report` |
| `context.py`, `dialog.py`, `notes.py`, `markup.py`, `readstate.py` | Оценка размера запроса `RequestSize`, многоступенчатое сжатие контекста `fold_old_results` (начиная с `_fold_task_code`), сериализация диалога при парковке, персистентные заметки/todo, разметка оглавления (`cb_v4`, RU/EN-метки) и журнал повторных чтений (`cb_v5`) |
| `tools.py`, `tools_base.py`, `tools_schemas.py`, `tools_fs.py`, `tools_exec.py`, `tools_script.py`, `tools_host.py`, `script.py`, `sandbox.py` | Набор инструментов `ToolBox`, файловые/командные инструменты, персистентный Python-воркер (`PROLOGUE`, `source`/`replace_source`/`outline`, AST-граф кода, автовывод определения в `grep`, `PipeSession`), хостовые вызовы `HostCalls` |
| `model.py`, `adapters.py`, `textmode.py`, `spend.py`, `repo.py`, `spec.py`, `paths.py`, `task_paths.py`, `task_code.py`, `resources.py`, `prompt.py`, `prompt_en.py`, `prompt_texts.py`, `remote.py` | Клиент шлюза `GatewayChat`, адаптеры вызова (`tool`/`text`/`text_bracket`, все блоки кода и `<function=...>`), учёт расхода `MeteredChat`/`JobSpend`, управление ветками `wip/*` → `agent/*` (`AgentRepo`, `_take_base_updates`), блок стартового кода `<task_code>`, сборка системных промптов и read-only ресурсов зависимостей |

### Шлюз моделей, бот, фиксапы, гигиена и утилиты

| Пакет / каталог | Файлы и назначение |
|---|---|
| `src/sa_home_devlab/models/` | `app.py` (`run_models`), `gateway.py` (`Gateway`, `UsageSniffer`, `trim_reasoning`), `backends.py` (`OpenAiBackend`), `hubclient.py` (`HubClient` с кэшем `/api/introspect`), `ledger.py` (SQLite `ledger.sqlite`), `limits.py` (`RateWindow`), `neighbor.py` (`NeighborGate`), `slice.py` (`SliceControl`) |
| `src/sa_home_devlab/bot/` | `spec.py` (`BOT`, `event_routes`), `handlers.py` (`/jobs`, `dj:*`, `dl:*`), `hub_call.py`, `notifier.py` (`DevlabNotifier`), `notify.py` (рендер уведомлений и алертов БД/Git), `jobs_view.py` (HTML-карточки `InputRichMessage`), `textfmt.py` |
| `src/sa_home_devlab/fixups/` | `devlab.py` (7 фиксапов хоста и шаблон скрипта `/usr/local/libexec/sa-home-devlab`), `privileged.py` (реэкспорт хелперов из `sa_home_node.fixups.privileged`) |
| `src/sa_home_devlab/hygiene/` | `checker.py`, `cli.py`, `__main__.py`, `__init__.py` — беззависимостная проверка комментариев, докстрингов, `# WHY:`/`# INVARIANT:` и запрещённых паттернов |
| `src/sa_home_devlab/utils/` | `code_comments.py` — быстрая проверка комментариев/докстрингов для хостовых вызовов агента |
| `tools/` | `check_imports.py` + `legacy_imports.toml` (проверка границ пакетов), `check_types.py` (дифференциальный запуск `ty check` по изменённым файлам `src/`) |
