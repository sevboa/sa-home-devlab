# Справочник CLI: `nodectl devlab`

Плагин регистрирует группу подкоманд `nodectl devlab <команда>` через `src/sa_home_devlab/ctl.py:CTL_COMMANDS` (интеграция с [CLI `sa-home-node`](https://github.com/sevboa/sa-home-node/blob/main/docs/ctl.md)).

## Общие параметры и конфигурация

- **Адрес хаба (`connect.hub_url`):** вычисляется из `[devlab_hub]` (`hub_node`, `bind_host`, `port`). Если `hub_node` не задан или совпадает с `node.id` / локальным hostname, используется `bind_host` (или hostname).
- **Токен клиента:** хранится в `~/.config/sa-home/devlab-token` (права `0600`), создаётся командой `nodectl devlab connect`. При ошибке `HTTP 401`/`403` команды предлагают повторить `connect`.
- **Имя проекта (`--project`):** для git-подкоманд (`snapshot`, `base`, `fetch`, `drop`) по умолчанию берётся имя корневого каталога текущего git-репозитория (`repo_root`).
- **Общие флаги парсера (`ctl.py:_add_arguments`):**
  - `--ref <ref>` (по умолчанию `HEAD`) — для `base`;
  - `--project <name>` — явное имя проекта на хабе;
  - `--client <name>` — для `snapshot` (по умолчанию `node.id`);
  - `--interval <float>` — период опроса в секундах (по умолчанию `20.0` для `wait`/`drain`, `10.0` для `watch`);
  - `--timeout <float>` — предел ожидания в секундах (по умолчанию `1800.0`);
  - `--kinds <k1,k2,...>` — фильтр видов событий для `watch`;
  - `--model <name>`, `--since <ISO>` — фильтры для `reviews`.

## Сводка всех 11 подкоманд

| Подкоманда | Аргументы | Коды возврата | Назначение |
|---|---|---|---|
| `connect` | — | `0`, `1`, код `claude` | Получить клиентский токен хаба и подключить HTTP MCP |
| `snapshot` | `[--project] [--client]` | `0`, `1` | Собрать снимок рабочего дерева и запушить в `test/<client>/<ts>-<sha>` |
| `wait` | `<job_id>... [--interval] [--timeout]` | `0`, `1`, `124` | Ждать терминального статуса, `waiting_owner` (включая `crane`), зависания (`stalled`) или приближения к лимиту (`limit`) по одному или нескольким заданиям |
| `watch` | `[job_id...] [--kinds] [--interval] [--timeout]` | `0`, `1` | Потоково читать непрочитанные события `devlab_inbox` до истечения `--timeout` |
| `reviews` | `[--model] [--since]` | `0`, `1` | Вывести сводную таблицу ревью по моделям |
| `drain` | `[--interval] [--timeout]` | `0`, `1`, `124` | Запарковать исполнитель, дождаться освобождения и перезапустить службу `devlab` |
| `restore-backup` | `[backup_path]` | `0`, `1` | Восстановить `hub.sqlite` из проверенного резервного снимка |
| `quota-unlock` | `<имя>` | `0`, `1` | Снять суточный лимит внешней модели на текущие местные сутки |
| `base` | `<name> [--ref] [--project]` | `0`, `1` | Принудительно запушить `--ref` в `base/<name>` на хабе |
| `fetch` | `<job_id> [--project]` | `0`, `1` | Забрать `agent/<job_id>` с хаба в локальную ссылку `refs/devlab/agent/<job_id>` |
| `drop` | `<branch>... [--project]` | `0`, `1` | Удалить ветки `base/*` и `agent/*` на хабе (с архивацией `agent/*`) |

## Подробное описание подкоманд

### `nodectl devlab connect` (`connect.py`)

1. Отправляет `POST /connect` на хаб с заголовком `X-Swarm-Token: <swarm.token>`. Хаб проверяет IP-адрес узла по `NodeDirectory` и выпускает (или заменяет) токен роли `client`.
2. Записывает токен в `~/.config/sa-home/devlab-token` (`0600`).
3. Создаёт при отсутствии пустые заготовки каталогов скилов `~/.claude/skills/{devlab-test,devlab}/SKILL.md`.
4. Печатает рекомендацию вызывать `devlab_test` с `wait=0` (и не превышать `TEST_WAIT_ADVICE_S = 240` с, чтобы не обрывать HTTP MCP по таймауту простоя).
5. Если бинарник `claude` найден в `PATH`, регистрирует HTTP MCP-сервер `devlab` (`claude mcp add --scope user --transport http devlab ...`), при конфликте переустанавливает его через `claude mcp remove`. Если `claude` отсутствует — печатает готовую команду для ручной настройки.

### `nodectl devlab snapshot` (`snapshot.py`)

Упаковывает текущее состояние git-репозитория (отслеживаемые, индексированные и неотслеживаемые файлы, не трогая рабочий индекс — через временный `GIT_INDEX_FILE` + `read-tree` / `add -A` / `write-tree` / `commit-tree`) в новый коммит от `HEAD` и пушит его на хаб в ветку `test/<client>/<unix_ts>-<sha7>`.

- В `stderr` печатает `проект <name>, коммит <sha12>`.
- В `stdout` печатает имя созданной ветки (удобно для передачи в `devlab_test`).

### `nodectl devlab wait <job_id>...` (`snapshot.py:wait_command`)

Опрашивает MCP-инструмент `devlab_status` с `peek=True` (`call_status`, чтобы опрос не сбивал `PollMemory` клиента в чате) по всем перечисленным `job_id` в каждом круге (дубликаты в списке убираются). События круга собирает `snapshot.round_event_lines` — все сработавшие задания круга печатаются сразу:

- **Терминальные статусы и `waiting_owner` (`wait_event_line`):** завершают ожидание с кодом `0`, печатая в `stdout` по одной JSON-строке:
  ```json
  {"id": "abc123", "status": "waiting_owner", "event": "question", "detail": "..."}
  ```
  - Поле `event`: `done`, `failed`, `stopped`, `question` (обычный вопрос в `waiting_owner`) либо **`crane`** (вопрос в `waiting_owner` с `crane: true` в статусе).
  - Поле `detail`: для `waiting_owner` — текст вопроса (`question`), для `failed`/`stopped` — причина (`reason`), обрезается до `WAIT_DETAIL_CHARS = 300` символов.
  - Поле `result`: добавляется для тестовых заданий, если результат уже присутствует.
- **Зависание (`stalled_activity_line`):** если у идущего задания `activity == "stalled"`, формируется `{"id": ..., "status": "running", "event": "stalled", "detail": "no steps for N min"}` (`N = idle_s // 60`).
- **Близость к лимиту (`limit_activity_line`):** при появлении нового ресурса в `near_limit` (≥ 70 % лимита отрезка) формируется `{"id": ..., "status": "running", "event": "limit", "detail": "steps 42/60"}` (несколько ресурсов через запятую).
- **Поведение на первом круге и повторные срабатывания:** если `stalled` или ресурс из `near_limit` присутствуют уже в **первом успешном круге** (`successful_rounds == 1`), строка один раз уходит в `stderr`, а ожидание продолжается; на следующих кругах новое `stalled` или новый ресурс `near_limit` печатается в `stdout` и завершает `wait` с кодом `0`. Множества `stalled_seen` и `near_limit_seen` подавляют повторы до смены активности/выхода ресурса или перехода задания в терминальный статус.
- **Таймаут (код `124`):** пишет сообщение в `stderr` и печатает в `stdout` краткую сводку `{"id": ..., "status": ...}` (плюс `result` при наличии) для каждого задания из списка, включая уже показанные `stalled`.
- **Ошибки (код `1`):** неизвестный `job_id` или ошибка JSON-RPC прерывают ожидание сразу; временная недоступность хаба выдерживается до `WAIT_MAX_HUB_FAILURES = 3` опросов подряд.

### `nodectl devlab watch [job_id...]` (`snapshot.py:watch_command`)

Живёт до истечения `--timeout` (`clock() > deadline`) и завершается с кодом `0`, потоково печатая непрочитанные сообщения из `devlab_inbox` по мере появления.

- **Запросы и пагинация:** для каждого уникального `job_id` (или по всему ящику клиента, если `job_id` не указаны) держит отдельный курсор и листает `devlab_inbox` страницами по `WATCH_PAGE = 100` сообщений (`unread=false`, `since=<cursor>`), пока приходит полная страница, проверяя `--timeout` между страницами.
- **Фильтрация:** выводятся только непрочитанные сообщения (`not message["read"]`). Без `--kinds` пропускаются `started` и `step_done` (`WATCH_DEFAULT_SKIP`); с `--kinds` выводятся только перечисленные виды.
- **Подтверждение прочтения:** если `job_id` не заданы (наблюдение за всем ящиком), после круга вызывается `devlab_ack(upto=<последний напечатанный seq>)`. При наблюдении за конкретными `job_id` сообщения прочитанными не помечаются.
- **Формат вывода (`stdout`, JSON-строки):**
  ```json
  {"seq": 42, "job_id": "abc123", "kind": "done", "payload": "..."}
  ```
  Сериализованный `payload` обрезается до `WATCH_PAYLOAD_CHARS = 300` символов.
- Пауза между кругами — `min(--interval, остаток --timeout)`. При `3` сбоях хаба подряд возвращает код `1`.

### `nodectl devlab reviews` (`snapshot.py:reviews_command`, `reviews.py`)

Запрашивает MCP-инструмент `devlab_reviews` с опциональными `--model` и `--since` и печатает CSV-подобную сводку по моделям (сортировка по убыванию числа заданий):

```text
модель, заданий, без правок %, частые метки, токенов/задание
```

Подсчитывает долю вердиктов `accepted`, топ-3 тега проблем и среднее число токенов на задание.

### `nodectl devlab drain` (`ctl.py`, `drain.py`)

Безопасный перезапуск локального исполнителя `devlab` через Proto-сокет узла:

1. Вызывает действие `park` на сервисе `devlab` (новые задания не берутся, бегущие агенты паркуются на границе шага).
2. Раз в `--interval` с (по умолчанию `20` с) опрашивает `get_state` сервиса `devlab`.
3. Как только `busy == false`, вызывает действие `restart` на сервисе `node` для перезапуска `devlab` и выходит с кодом `0`.
4. Если исполнитель не освободился за `--timeout` с — выходит с кодом `124` (рестарт не выполняется).

### `nodectl devlab restore-backup [path]` (`ctl.py`, `sqlite_backup.py`)

Восстанавливает `<data_dir>/hub.sqlite` из указанного файла снимка или последнего валидного снимка в `backup_dir` (`<data_dir>/backups` по умолчанию):

1. Захватывает `hub.lock` (`acquire_hub_lock`) — если `devlab_hub` запущен, немедленно завершается с ошибкой `1`.
2. Верифицирует выбранный снимок (`PRAGMA quick_check` через `?mode=ro&immutable=1`), копирует во временный файл, делает `fsync` и повторно верифицирует.
3. Переносит повреждённую БД в `hub.sqlite.corrupt.<utc>`, удаляет устаревшие `-wal`/`-shm`, атомарно ставит восстановленный файл на место и снимает маркер `hub.corrupt.notified`.

Типовой порядок восстановления:

```bash
nodectl stop devlab_hub && nodectl devlab restore-backup && nodectl start devlab_hub
```

### `nodectl devlab quota-unlock <имя>` (`ctl.py`)

Отправляет Proto-команду `quota_unlock` службе `devlab_hub` для указанной внешней модели (например, `cli-one`). Хаб сохраняет текущую местную дату в `state` и передаёт её исполнителю в ответе `heartbeat` до конца текущих местных суток. Неизвестная модель отклоняется с ошибкой (`1`).

### `base`, `fetch`, `drop` (`snapshot.py:branch_command`)

- **`nodectl devlab base <name> [--ref HEAD] [--project ...]`** — проверяет имя ветки (`[a-z0-9][a-z0-9._-]{0,63}`), резолвит локальный `--ref^{commit}` и делает `git push --force --no-verify` в `refs/heads/base/<name>` на хабе. Печатает `base/<name>` в `stdout`.
- **`nodectl devlab fetch <job_id> [--project ...]`** — забирает `refs/heads/agent/<job_id>` с хаба в локальную ссылку `refs/devlab/agent/<job_id>` (не засоряя локальные ветки) и печатает имя ссылки в `stdout`.
- **`nodectl devlab drop <branch>... [--project ...]`** — удаляет одну или несколько веток с префиксами `base/` или `agent/` на хабе. Для каждой ветки `agent/<id>` предварительно проверяет наличие `archive/agent/<id>`: если архива нет — атомарно пушит `archive/agent/<id>` вместе с удалением `agent/<id>`; если архив уже есть с тем же SHA — просто удаляет `agent/<id>`; если SHA архива расходится с веткой — отказывает с ошибкой.
