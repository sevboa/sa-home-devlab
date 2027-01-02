# Хаб `devlab_hub`

## 2027-01-02 — Возврат потерянных заданий по heartbeat

Новый модуль `hub/lost_jobs.py` (`LostJobs.note`, доступно как `HubStore.lost_jobs` в `hub/store.py`) отслеживает задания в статусе `running`, которые числятся за исполнителем, но отсутствуют в списке `protocol.FIELD_HELD_JOBS` из `executor_api.heartbeat` (`hub/executor_api.py`). Если задание отсутствует в каждом heartbeat не менее `LOST_AFTER_S` (`180` с), хаб возвращает его в очередь через `HubQueue.post_from_executor` с `MSG_REQUEUE`.

`devlab_hub` — singleton-служба роя (`src/sa_home_devlab/hub/app.py:run_hub`), выступающая единым источником истины для очереди заданий, эпиков, bare Git-репозиториев, токенов доступа, каталога живых моделей, ящика сообщений, логов и подписок чатов.

## Адрес прослушивания и запуск

При старте `run_hub` выполняет:

1. Вычисляет IP-адрес прослушивания (`address.resolve_bind_address`): используется `devlab_hub.bind_host`, а если он пуст — запускается `devlab_hub.address_command` (берётся первое слово первой непустой строки). При пустом результате или ошибке служба не стартует.
2. Захватывает эксклюзивную блокировку `<data_dir>/hub.lock` (`sqlite_backup.HubLock`). Повторный экземпляр завершается с `HubBusyError`.
3. Открывает `<data_dir>/hub.sqlite` (`HubStore.open`) с `synchronous="FULL"` и `PRAGMA quick_check` до включения WAL, затем применяет миграции до схемы v4 (`hub/schema.py:migrate`). При повреждении БД отправляет аварийное событие `devlab_hub_db_corrupt` и завершается; при успешном открытии удаляет маркер `hub.corrupt.notified`.
4. Подключает отправитель Open WebUI (`WebUiClient`), создаёт советчика постановки `TaskAdvisor(cfg.advisor, store)` (`ADVISOR_KEY`), переписывает устаревшие или пропавшие хуки `pre-receive` в bare-репозиториях под текущий `sys.executable` (`repos.refresh_hooks`), приводит конфиг репозиториев к `REPO_CONFIG` включая `core.fsync` (`repos.ensure_repo_config`) и возобновляет незавершённые эпики (`epics.resume_all`).
5. Поднимает `ServiceLink` к сокету ноды, `ProtoServer` (`HubService` на `devlab_hub.socket`), HTTP-приложение (`build_hub_app` на `host:port`) и фоновые циклы:
   - `purge_loop` (раз в 24 ч) — очистка старых прочитанных сообщений, таблиц `job_progress`/`job_live`, логов завершённых тестовых заданий и брошенных веток `wip/*` старше `mailbox_retention_days`;
   - `wake_loop` (каждые 60 с) — пробуждение спящего исполнителя (`ExecutorWaker`);
   - `stall_loop` (каждые `stall_check_s`, по умолчанию 60 с) — фиксация зависших и ожидающих заданий;
   - `fsck_loop` (задержка старта 5 мин, далее не чаще раза в 24 ч по `<data_dir>/git.fsck.last`) — проверка bare-репозиториев;
   - `backup_loop` (каждые `backup_interval_s`, если `> 0`) — резервное копирование SQLite.

## Аутентификация, IP-проверка и матрица ролей

Все HTTP-маршруты, кроме помеченных `@public`, проходят `hub/http.py:auth_middleware`:

1. Из заголовка `Authorization: Bearer <token>` извлекается токен (`dlh_<urlsafe>`), его SHA-256 хэш (`HubStore.authenticate`, `hash_token`) ищется среди неотозванных записей таблицы `tokens`.
2. Определяется узел-источник `source = principal.node or principal.name`. `NodeDirectory` (`hub/nodes.py:SwarmNodes`, кэш 30 с из `get_state().peers` + DNS-резолв IPv4 с таймаутом 3 с) возвращает разрешённые IP узла. Если `request.remote` отсутствует в списке — возвращается `403 Forbidden`.
3. **Изоляция токенов со списком инструментов (`principal.tools`):** при выпуске токена с явным параметром `tools` обязательно задаётся `node` (отличный от `name`), разрешаются только известные имена из `TOOLS_BY_NAME`, а HTTP-запросы к `/api/*` и `/git/*` безусловно отклоняются с `403 Forbidden`. Внутри `/mcp` такой токен видит и может вызывать только выданные инструменты.
4. Декоратор `@roles(...)` проверяет совпадение `principal.role` с допустимыми ролями маршрута (`client`, `executor`, `gateway`).

| Эндпоинт | Метод | Роли / доступ | Назначение |
|---|---|---|---|
| `/health` | `GET` | `@public` | Проверка живости (`{"ok": true, "service": "devlab_hub"}`) |
| `/connect` | `POST` | `@public` + `X-Swarm-Token` + IP узла роя | Выпуск/замена клиентского токена (`ROLE_CLIENT`) по IP-адресу узла (`connect_http.py`) |
| `/mcp` | `POST` | `client` | MCP JSON-RPC 2.0 (`mcp_http.py`) |
| `/api/silence` | `GET`, `POST` | `client` | Чтение и установка/снятие тишины GPU (`http.py`) |
| `/api/claim` | `POST` | `executor` | Атомарная выдача задания по `models`, `kinds`, `busy_bases` (`executor_api.py`) |
| `/api/post` | `POST` | `executor` | Публикация сообщения исполнителя (`started`, `step_done`, `question`, `done`, `failed`, `stopped`, `test_done`, `requeue`) |
| `/api/log` | `PUT` | `executor` | Потоковая загрузка файла лога (`?name=...`, заголовок `X-Devlab-Job`; до 8 МиБ для `steps.jsonl`, до 50 МиБ для `output.log`/`junit.xml`) |
| `/api/poll` | `POST` | `executor` | Получение команд клиента для данного исполнителя с курсора `since` |
| `/api/catalog` | `POST` | `executor` | Каталог моделей живых шлюзов с URL (`with_urls=True`) |
| `/api/heartbeat` | `POST` | `executor`, `gateway` | Обновление живости; для `executor` — запись `progress`/`live` и ответ `{queued, silence, local_demand, quota_unlocked}`; для `gateway` — приём каталога/квот и ответ `{shared_used}` |
| `/api/introspect` | `POST` | `gateway` | Проверка токена и IP исполнителя для авторизации на шлюзе моделей (`200` или `404`) |
| `/git/<project>.git/<rest>` | `*` | `client`, `executor` | CGI-прокси в `git http-backend`, ограничен семафором `MAX_CONCURRENT = 4` (`git_http.py`) |

## Bare Git-репозитории, ACL `pre-receive` и `git fsck`

Репозитории проектов хранятся в `<data_dir>/git/<project>.git` (`hub/repos.py`). При инициализации (`init_bare`) и при каждом старте (`ensure_repo_config`) задаются настройки:

- `http.receivepack = true`
- `receive.denyDeletes = false`
- `receive.denyNonFastForwards = false`
- `core.fsync = objects,derived-metadata,reference`

Каждая отправка (`git push`) проверяется хуком `pre-receive`, который запускает `python -m sa_home_devlab.hub.refpolicy` с переменными окружения `DEVLAB_ROLE` и `REMOTE_USER`, проброшенными `git_http.py`. Разрешены операции только над `refs/heads/*` (теги и прочие refs запрещены):

| Роль | Префикс ветки | Разрешённые операции |
|---|---|---|
| `executor` | `wip/*` | `create`, `update`, `delete` |
| `executor` | `agent/*` | `create`, `update` |
| `executor` | `test/*` | `delete` |
| `client` | `base/*` | `create`, `update`, `delete` |
| `client` | `agent/*` | `delete` |
| `client` | `archive/agent/*` | `create` |
| `client` | `test/<user>/*` | `create`, `update` (только в собственном пространстве `REMOTE_USER`) |
| `gateway` / прочие | любые | запрещено |

Проверка целостности `repos.fsck_all` выполняет `git fsck --connectivity-only` с префиксом `ionice -c3 nice -n 19` (при наличии утилит) и таймаутом 15 мин (`FSCK_TIMEOUT_S = 900.0`). Превышение таймаута логируется как `WARNING` и не считается повреждением; ненулевой код возврата вызывает `ERROR` и рассылку события `protocol.EVENT_HUB_GIT_CORRUPT` (`devlab_hub_git_corrupt`) в шину роя.

## Схема SQLite v4 и резервное копирование

Файл `<data_dir>/hub.sqlite` управляется `hub/schema.py` (`SCHEMA_VERSION = 4`) и содержит таблицы:

- `tokens` — `(name, role)` PK, SHA-256 `hash` UNIQUE, `created`, `revoked`, `tools`, `node`;
- `heartbeats` — `(name, role)` PK, JSON `data`, `seen` (живость — окно `HEARTBEAT_FRESH_S = 120` с);
- `state` — произвольное персистентное состояние key/value (включая `gpu_silence`);
- `projects` — реестр проектов;
- `jobs` — задания с автоинкрементным `seq`, коротким 6-символьным `id`, статусом, приоритетом, `params` (JSON), `tokens`, `cost_usd`, `active_seconds`, `active_since` и индексом `jobs_queue (status, priority DESC, seq)`;
- `messages` — двунаправленный журнал событий (`direction`: `client` / `executor`) с отметкой `read_at`;
- `job_progress`, `job_live` — живой прогресс и фазы выполняемых заданий;
- `reviews` — вердикты и теги проблем по `job_id`;
- `epics`, `epic_tasks` — состояние эпиков и их шагов (миграция v2 → v3 добавила колонки `epics.final_job_id` и `epics.final_fix_rounds`);
- `watch_subscriptions` (миграция v1 → v2) — подписки `(chat_id, watched_id)` для чатов Open WebUI;
- `task_advices` (миграция v3 → v4) — журнал советчика постановки (`id`, `client`, `project`, `title`, `advices`, `reply`, `created_id`, `created`).

> **Откат схемы:** старая версия хаба отказывается открывать `hub.sqlite` с более высоким `PRAGMA user_version`. Лишние колонки `epics` и таблица `task_advices` старому коду не мешают — при откате на остановленном хабе достаточно выставить прежний `PRAGMA user_version` (например `PRAGMA user_version = 2`).

Резервное копирование (`sqlite_backup.py`, `hub/backup.py`) работает через `sqlite3.backup()` в файл `hub-<utc>.sqlite` внутри `backup_dir` (`<data_dir>/backups`), переключает снимок в `PRAGMA journal_mode=DELETE`, вызывает `os.fsync`, переименовывает атомарно, верифицирует через `PRAGMA quick_check` в режиме `?mode=ro&immutable=1` и ротирует по числу поколений (`backup_keep = 48`). При сбое `quick_check` при старте хаб отправляет событие `protocol.EVENT_HUB_DB_CORRUPT` (`devlab_hub_db_corrupt`) через `ctx.broadcast` или временный `ProtoServer` и пишет маркер дедупликации `hub.corrupt.notified`. Восстановление выполняется командой `nodectl devlab restore-backup` (см. [ctl.md](ctl.md)).

## Модульная очередь `HubQueue`

`HubQueue` (`hub/queue.py`) агрегирует специализированные компоненты:

- `QueueTransactions` (`queue_transactions.py`) — сериализация транзакций SQLite;
- `QueueDispatch` (`queue_dispatch.py`) — выдача заданий исполнителям;
- `QueueProjects` (`queue_projects.py`) — реестр проектов (`PROJECT_NAME_RE`);
- `QueueInbox` (`queue_inbox.py`) — клиентский ящик, `ack` и `poll` исполнителя (фильтрующий устаревшие `stop`, перекрытые последующим `resume`);
- `QueueEvents` (`queue_events.py`) — `wait_terminal`, список наблюдателей (`observers`, куда подключается `HubEpics.sync`), публикация `devlab_job` в шину (`epic_of_job` учитывает и финальные тестовые задания эпика; `level = low` у `question`, `stalled`, `limit_warning`, `executor_offline`, `epic_waiting`, `failed`, `stopped`, `done` вне эпика и у `test_done` финального прогона, после которого эпик стал `done`) и push-доставка в Open WebUI;
- `QueueObservation` (`queue_observe.py`) + `job_activity.py` + `limit_watch.py` — учёт `progress`/`live` (включая `segment_steps`, `max_steps`, `max_tokens` и паузу `active_since` на фазе `model_wait`), контроль перехода порога 70 % лимита отрезка (`limit_watch.crossed`), детекция застоев (`job_news`, `flag_stalled`), расчёт `activity`/`idle_s` и очистка по `retention_days`;
- `QueueReviews` (`queue_reviews.py`) — запись (`QueueReviews.add`) и выборка (`QueueReviews.select`) ревью;
- `QueueLookup` (`queue_lookup.py`) — чтения заданий, пагинация, статистика шагов и ожидание слота;
- `transitions.py` — валидация переходов `protocol.TRANSITIONS` (`TransitionRefused`) и пересчёт `active_seconds`.

### Порядок выдачи и планирование (`QueueDispatch.claim`)

Задания выдаются из статуса `queued` только после того, как все зависимости из `params.depends_on` перешли в `done` (`READY_SQL`), и при соблюдении следующих правил:

1. **Приоритет (`QUEUE_ORDER_SQL`):**
   - `kind = 'test'` всегда первее `agent` и `ask`;
   - далее `purpose`: `fix` (0) → `dev` (1) → `bench` (2);
   - внутри группы: `priority DESC`, затем FIFO по `seq ASC`.
2. **Окна стенда (`bench_windows`):** задания с `purpose = 'bench'` выдаются только внутри настроенных интервалов `"HH:MM-HH:MM"` (поддерживаются ночные окна через полночь; пустой список разрешает всегда).
3. **Занятые базы (`busy_bases`):** агентское задание не выдаётся, если его `base_branch` уже занята другим слотом на этом исполнителе.
4. **Активация запасной модели (`fallback`):** если у задания указан `fallback`, находящийся среди доступных моделей исполнителя, хаб может переключить задание на `fallback`, когда основная модель занята в другом `running`-задании либо отсутствует в `live_models`. Прежняя модель сохраняется в `params.original_model`. Каталог моделей (`HubStore.models`) принимает модели и лимиты также из heartbeat исполнителя (`kind = "external"`); модель с `limits[name].quota_ok = false` остаётся в каталоге, но исключается из `live_models` при выдаче (задание с `fallback` уходит запасной модели, без `fallback` ждёт).
5. **Снятие суточного лимита (`quota_unlock`):** Proto-действие `quota_unlock` на `HubService` записывает текущую местную дату для известной внешней модели в таблицу `state` и передаёт её в ответе `heartbeat` (`quota_unlocked`); на следующие местные сутки снятие не действует.
6. **Автоповторы (`requeue`):** при получении `MSG_REQUEUE` от исполнителя задание возвращается в `queued` с инкрементом `params.attempts` до предела `TEST_MAX_REQUEUES = 2` или `AGENT_MAX_REQUEUES = 2`, после чего переводится в `failed` с уведомлением зависимых заданий (`MSG_DEPENDENCY_FAILED`).
7. **Цикл автофикса (`fix_model`):** если тестовое задание (`devlab_test`) с заданным `fix_model` завершилось с ненулевым `exit_code`, `queue_jobs.maybe_fix_job` автоматически ставит агентское задание с профилем `executor-xs` (`FIX_PROFILE`) и `purpose = 'fix'` (до `FIX_MAX_ROUNDS = 2` кругов; при исчерпании шлёт `MSG_FIX_EXHAUSTED`). После успешного завершения фикс-агента `maybe_retest` автоматически ставит повторный тестовый прогон ветки `agent/<fix_job_id>`.
8. **Ревью по диффу (`compare_ref`):** `devlab_submit(..., compare_ref=...)` сохраняет ветку сравнения в `params.compare_ref` после проверки синтаксиса (`check_ref_name`, запрет `..`), существования ветки и непустоты сравнения (`_nothing_to_review` через `repos.is_ancestor(base_branch, compare_ref)`: если в `base_branch` нет коммитов сверх `compare_ref`, возвращается ошибка `review_diff_empty`). Исполнитель материализует дифф `compare_ref...<base>` в `plans/review/<job_id>.diff`.
9. **Нестабильные тесты (`flaky`):** `hub/queue.py:_test_result` валидирует поле `flaky` (`list[dict]`, ошибка `test_done_flaky`) наравне с `failures`, а `devlab_test` и `devlab_status` отдают `flaky` и `summary.flaky` (старые исполнители без `flaky` остаются совместимы).

### Предупреждение о лимите 70 % (`limit_watch.py`, `queue_observe.py`)

Исполнитель передаёт в живых данных `segment_steps`, `max_steps` и `max_tokens` (`agent/spend.py`). Корневой модуль `limit_watch.py` считает ресурс (`steps`, `tokens`) близким к лимиту при целочисленном условии `used * 10 >= maximum * 7` (`threshold(maximum) = maximum * 7`).

Когда `QueueObservation.note_live` фиксирует переход через порог для идущего задания агента (`limit_watch.crossed`: предыдущее значение было ниже порога, отсутствовало либо превышало новое — начался новый отрезок):

- клиенту один раз записывается сообщение `limit_warning` с `payload = {resource, used, max}` (входит в `INBOX_KINDS` по умолчанию);
- в шину публикуется событие `devlab_job` с `kind = "limit_warning"`, `level = "low"` и текстом `limit_watch.bus_text` (например `шаги 42/60`);
- подписанным чатам Open WebUI уходит `[devlab] <job_id>: близко к лимиту — <text>` с уникальным `event_id = "limit:<job_id>:<message_no>"` (`HubWatchPush.on_limit_warning`).

## MCP-интерфейс (29 инструментов и 2 ресурса)

Эндпоинт `POST /mcp` (`hub/mcp_http.py`) реализует JSON-RPC 2.0 (версии протокола `2025-06-18`, `2025-03-26`, `2024-11-05`; уведомления без `id` возвращают `202`). Реестр описан в `hub/mcp_tools.py`: 28 инструментов доступны по умолчанию (`TOOLS`), ещё 1 (`devlab_guide`) выдаётся явно через ограничение `tools` токена (`GUIDE_TOOL`, входит в `TOOLS_BY_NAME`).

| Группа / модуль | Инструменты |
|---|---|
| Модели и проекты (`mcp_jobs.py`, `mcp_repos.py`) | `devlab_models`, `devlab_project_add`, `devlab_projects` |
| Задания (`mcp_jobs.py`) | `devlab_submit` (параметры `goal`, `bounds`, `example`, `sources`, `title`, `base_branch`, `priority`, `profile`, `purpose`, `depends_on`, `fallback`, `compare_ref`, `advice_id`, `advice_reply`; устаревший `task` отклоняется), `devlab_test`, `devlab_test_log`, `devlab_ask`, `devlab_list`, `devlab_status` (`id`, `peek`), `devlab_resume`, `devlab_stop`, `devlab_release` |
| Эпики (`mcp_epics.py`) | `devlab_epic_submit` (включая `advice_id`, `advice_reply`), `devlab_epic` (с блоком `final_run`), `devlab_epic_resume`, `devlab_epic_stop`, `devlab_epic_delete` |
| Ящик и диалог (`mcp_inbox.py`) | `devlab_inbox`, `devlab_ack`, `devlab_answer`, `devlab_watch`, `devlab_unwatch` |
| Ревью (`mcp_jobs.py`) | `devlab_review` (вердикты: `accepted`, `accepted_with_fixes`, `resumed_with_step_list`, `redone`, `abandoned`; теги проблем: `loop`, `missed_case`, `unhandled_error`, `debug_leftover`, `comments`, `rules`, `scope`, `task_spec`, `env`), `devlab_reviews` |
| Работа с репозиторием без git (`mcp_repos.py`) | `devlab_branches`, `devlab_base`, `devlab_file`, `devlab_diff` |
| Справка (`mcp_tools.py`, opt-in) | `devlab_guide` (читает `<content_dir>/devlab_guide.<lang>.md` либо `task_template.architect_section()`) |

**Ресурсы MCP (`resources/list`, `resources/read`):**

- `devlab://task-template` — шаблон структуры задания (`resources/task-template.{md,en.md}`);
- `devlab://usage` — памятка по работе с инструментами (`resources/usage.{md,en.md}`).

**Локализация и видимость:**

- `devlab_hub.tools_lang` (`"en"` по умолчанию или `"ru"`) выбирает каталог `hub/resources/tools.<lang>.toml` (`hub/tool_texts.py:ToolTexts`) для `instructions`, схем, описаний параметров, ресурсов и текстов `HubError` (`Phrase`/`Phrases`). `str(HubError)` всегда рендерится по-русски для логов и Telegram.
- `devlab_hub.all_jobs_clients` перечисляет клиентов, которые через MCP видят задания всех клиентов (`ctx.job_owner() == None`) и могут фильтровать `devlab_list` по параметру `client`.
- `devlab_hub.architect_model` (по умолчанию пусто) задаёт модель для заданий `architect-answer` в эпиках; если указана отличная от `task.model` модель (в том числе внешняя `kind = "external"`), хаб автоматически ставит `fallback = task.model`.
- Заголовок `X-Devlab-Session` сохраняется в `params.session` для заданий `devlab_submit` и `devlab_ask` (используется для фильтрации в `sa_home_devlab.channel`).
- `devlab_inbox` по умолчанию возвращает только непрочитанные события из `INBOX_KINDS` (включая `limit_warning`, без `started`, `step_done` и `tail` тестов, со строками до 1500 символов и до 10 `failures`) и сразу помечает их прочитанными (`mark_read`).
- Проверка строки `Проверка:` / `Check:` (`hub/task_parts.py:check_files_of`) понимает и английскую метку, отсекает поясняющий текст после списка `.py`-файлов, а поиск существующих тестов (`repos.tests_listing` через `hub/tests_layout.py:in_tests_dir`) видит тесты и в каталогах плагинов (`plugins/*/tests/`), исключая `ref/`.

### Живое состояние задания, `crane` и защита от опроса (`job_activity.py`, `mcp_views.py`, `poll_memory.py`)

Для выполняющегося задания агента (`status = running`, `kind = agent`) `devlab_status` дополняет ответ полями:

- **`activity` и `idle_s` (`hub/job_activity.py`):** последним шагом (`last_news`) считается максимум из `started`, последнего не-`stalled` сообщения и `job_progress.changed` (`QueueObservation.job_news`); `idle_s = max(0, now - last_news)`. Приоритет классификации `running_agent_activity`:
  1. `executor_silent` — нет обновлений `job_live` дольше `HEARTBEAT_FRESH_S` (`120` с) от `max(started, live_changed_at)`;
  2. `model_wait` или `finish_tests` — свежая фаза (`live_changed_at >= started`);
  3. `stalled` — последнее сообщение `stalled` новее `last_news`;
  4. `quiet` — `idle_s >= QUIET_S` (`600` с);
  5. `working` — во всех остальных случаях.
- **`near_limit` (`mcp_views.live_fields`, `limit_watch.near`):** непустой список ресурсов (`steps`, `tokens`), достигших 70 % лимита отрезка (если пуст, поле не добавляется).
- **`crane: true` (`mcp_views.status_message`):** добавляется в `devlab_status` и строки `devlab_list`, если сообщение вопроса/причины помечено `payload.crane = true`; у обычных вопросов поля нет.

`hub/poll_memory.py:PollMemory` хранит в памяти процесса LRU-кэш отпечатков последних ответов (до `REMEMBERED_REPLIES_MAX = 1024` ключей `(client, tool, arguments)`). При повторном вызове `devlab_status` или `devlab_inbox` с идентичным результатом в ответ добавляются `"unchanged": true` и `note` (для идущего задания агента — `poll_memory.running_note(activity, idle_s)`). Из хэша `devlab_status` исключаются счётчики `protocol.PROGRESS_COUNTER_FIELDS` (`active_s`, `idle_s`, `tokens`, `cost_usd` и `LIVE_VIEW_FIELDS`, включая `segment_steps`, `max_steps`, `max_tokens`), тогда как `activity` и `near_limit` **входят** в отпечаток — их изменение снимает `unchanged`.

Параметр `peek=true` (`protocol.FIELD_PEEK`) у `devlab_status` возвращает тот же ответ без обращения к `PollMemory`: его использует `nodectl devlab wait`, чтобы фоновые опросы не сбивали подсказку следующему вызову клиента в чате.

### Советчик при постановке (`task_advisor.py`, `task_advices.py`, `mcp_advice.py`)

Если в `[devlab_hub.advisor]` указана модель и проект входит в `projects`, `devlab_submit` (кроме `purpose="bench"`) и `devlab_epic_submit` после всех проверок и до создания сущности вызывают `TaskAdvisor.advise` (один `ask`-запрос от клиента `task-advisor` с `prompt_file`, текстовыми файлами из «Источников» на `base_branch` и текстами задач).

- При наличии замечаний возвращается `{"created": false, "advice_id": ..., "advices": [...], "check_by_running": [...], "next": ...}` (до 3 советов, цитата каждого проверяется по показанному тексту), а запись сохраняется в `task_advices`. Повторный вызов с `advice_id` и непустым `advice_reply` валидирует пару (`TaskAdvices.check_reply`), создаёт задание/эпик без нового вопроса и фиксирует `reply` и `created_id` (`TaskAdvices.close`).
- При отсутствии советов или недоступности/таймауте советчика задание создаётся сразу (при сбое — с предупреждением `advice_absent`, а висящий `ask` останавливается). Подробнее о схеме ответа и конфиге см. [ask.md](ask.md).

## Подписки чатов Open WebUI (`watch`, `watch_push`, `webui`)

Инструменты `devlab_watch` и `devlab_unwatch` управляют таблицей `watch_subscriptions` (`hub/watch.py:HubWatch`). Подписка на идентификатор эпика автоматически покрывает все его задания, включая финальное тестовое задание (`HubWatch.epic_of_job` проверяет и `epic_tasks`, и `jobs` вида `test` с `params.epic`).

После коммита транзакции `QueueEvents.push_watch` (из `post_from_executor` и `post_from_client` для `stop`), `QueueEvents.push_limit_warning` (из `QueueObservation.note_live`), `QueueEvents.push_review` (из `QueueReviews.add`) и `HubEpics._announce_done` (из `_advance_final_run` после зелёного финального прогона) вызывают `HubWatchPush` (`hub/watch_push.py`), который формирует сообщения вида `[devlab] <id>: ...` со стабильными `event_id` (`job:<id>:<status>`, `limit:<id>:<message_no>`, `review:<id>:<verdict>`, `epic:<id>:done`).

`WebUiClient.send` (`hub/webui.py`) при непустом `webui_url` ставит фоновую задачу `_deliver` (не блокируя очередь): читает `GET /api/v1/chats/<chat_id>` для получения `chat.history.currentId` и отправляет `POST /api/chat/completions` с `session_id = "devlab:<event_id>"` и отдельными UUID для `id` и `user_message.id`. Ошибки доставки только логируются; при останове `WebUiClient.close()` дожидается активных задач.

## Тишина GPU и будильник исполнителя

- **Тишина GPU (`silence.py:SilenceService`):** хранится в таблице `state` под ключом `gpu_silence` в формате JSON `SilenceState(until, started_at, set_by)` (`until = null` — бессрочно). Управляется через `GET/POST /api/silence` или Proto-действие `silence`. Во время активной тишины `executor_api.claim` исключает локальные модели (`remote = false`) из выдачи, а облачные выдаются как обычно; в ответе `heartbeat` исполнителю передаётся `silence` и `local_demand = false`.
- **Будильник (`hub/waker.py:ExecutorWaker`):** раз в 60 с проверяет наличие работы (`QueueDispatch.pending_work`: готовые задания в `queued` с учётом `bench_windows` либо непрочитанные команды исполнителю, кроме `release`, у незавершённых заданий; либо `QueueDispatch.running_work`: любое задание в статусе `running`). При пустом `executor_node` не работает. Если исполнитель не слал heartbeat дольше 120 с и тишина GPU не активна, не чаще раза в 10 мин (`WAKE_BACKOFF_S = 600`) вызывает `sa_home_node.wake.ready.ensure_service_ready` для узла `executor_node` с `MemoryWakeCache`. Если попытка пробуждения вернула не `READY` — неудача; после двух неудач подряд (`on_unreachable`) разово рассылается событие `protocol.EVENT_EXECUTOR_UNREACHABLE` (`devlab_executor_unreachable`) с данными `{"node": ...}` (через `ctx.broadcast` либо сервер хаба, как `EVENT_HUB_GIT_CORRUPT`; оповещение в `app.py`); серия неудач завершается при `READY` или свежем heartbeat исполнителя, ошибка `on_unreachable` только логируется. Бот (`bot/spec.py`, текст в `bot/notify.py:render_unreachable`) отправляет подписанным чатам (`EVENT_EXECUTOR_UNREACHABLE`) сообщение `Исполнитель devlab «<node>» не просыпается, задания ждут` с `dedup_key = devlab-unreachable:<env id>`.
  - 2027-01-02: добавлено пробуждение по `running_work()` и оповещение `EVENT_EXECUTOR_UNREACHABLE` после двух неудач подряд.

## Proto-сервис `HubService` (9 действий роя)

`hub/service.py:HubService` регистрируется на Unix-сокете `devlab_hub.socket` и предоставляет действия шины `sa-home-node`:

| Действие | Параметры | Назначение |
|---|---|---|
| `issue_token` | `name`, `role`, `tools?`, `node?` | Выпуск токена (с валидацией имени узла по `NodeDirectory`) |
| `revoke_token` | `name`, `role?` | Отзыв активного токена |
| `silence` | `minutes?`, `off?` | Включение (от 1 мин или бессрочно) / снятие тишины GPU |
| `owner_inbox` | `since?`, `limit?` (до 200) | Чтение ящика всех клиентов для `DevlabNotifier` (`since < 0` возвращает текущий `max_seq`) |
| `owner_jobs` | `offset?`, `limit?` (20 / до 50) | Страница активных заданий с шагами, зависимостями, `live`-полями и сводкой активных эпиков |
| `owner_job` | `id` | Полная карточка задания для Telegram-бота, включая текст последнего вопроса |
| `owner_task` | `id` | Заголовок и полный текст `task` задания |
| `owner_post` | `id`, `kind`, `text?`, `model?` | Отправка сообщения (`answer`/`resume`/`stop`/`release`) от имени владельца с пометкой `via = "telegram"` |
| `owner_epic_post` | `id`, `kind` (`resume` \| `stop`) | Возобновление или останов эпика владельцем |
