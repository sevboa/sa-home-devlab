# devlab_list: фильтрация по клиенту

2026-12-11. `devlab_list` (`mcp_jobs.list_jobs`) теперь поддерживает параметр `client`.
Поведение зависит от роли principal:
- Роль `client` — видит только свои задания (как раньше), параметр `client` игнорируется.
- Не-клиентские роли (`executor`, `gateway`) — видят все задания; параметр `client` фильтрует по имени клиента.

2026-12-17. `devlab_list` отдаёт страницу `{total, offset, limit, jobs}`: свежие первыми, `limit` по умолчанию 20, максимум 50, `offset` сдвигает начало. В строках нет `params`, есть `profile`.

Настройка `all_jobs_clients` секции `[devlab_hub]` — список имён клиентов. Токен с таким именем видит все задания (статус, лог теста, ответ, возобновление, остановка, освобождение, эпики), а свои постановки идёт от своего имени.

```toml
[devlab_hub]
all_jobs_clients = ["web"]
```

Поле `role` добавлено в `mcp_core.Context` (по умолчанию `ROLE_CLIENT`), передаётся из `mcp_http.py` при создании контекста.

## 2026-12-29: предупреждение о лимите и стоп-кран в статусе

Исполнитель шлёт в живых данных `segment_steps` (шаги текущего отрезка), `max_steps`, `max_tokens`
(`agent/spend.py`); порог 70 % считает `limit_watch.py` (корень пакета): ресурс близок к лимиту, если
`used * 10 >= maximum * 7` в целых числах (`threshold(maximum) = maximum * 7`, сравнение в `near` и `crossed`). Когда `hub/queue_observe.py` (`note_live`) видит переход через порог
(`limit_watch.crossed`: прежнее значение ниже порога, отсутствовало или больше нового — начался новый
отрезок), хаб один раз посылает клиенту сообщение `limit_warning` с payload
`{resource, used, max}`, шлёт шину `devlab_job` с `kind: limit_warning`, level low, text «шаги 42/60»
(`limit_watch.bus_text`) и подписчикам чата «[devlab] abc123: близко к лимиту — шаги 42/60»
(`hub/watch_push.py`, `on_limit_warning`); id чат-событий уникальны по номеру сообщения. `limit_warning`
входит в виды `devlab_inbox` по умолчанию (`hub/mcp_limits.py`, `INBOX_KINDS`).

Поля `segment_steps`, `max_steps`, `max_tokens` попадают в `devlab_status` через `mcp_views.live_fields`
(`protocol.LIVE_VIEW_FIELDS`) и в отпечаток `unchanged` не входят; `near_limit` — список ресурсов за
порогом, только у идущего задания агента, пустого списка нет и в отпечаток входит
(`mcp_views.live_fields`, `limit_watch.near`). Вопрос с `crane: true` (`protocol.PAYLOAD_CRANE`)
даёт поле `crane: true` в `devlab_status` и строках `devlab_list` (`mcp_views.status_message`);
у обычного вопроса поля нет. `PollMemory.mark` больше не принимает `note`: подсказку пишет `mcp_jobs.status`.

## 2026-12-29: нестабильные тесты перезапускаются на исполнителе

После красного прогона pytest (`executor/flaky.py`: `rerun_plan`, `merge`) упавшие тесты (не больше пяти, без ошибок сбора) запускаются ещё раз одним прогоном без xdist (`agent/tools_exec.without_xdist`) с идентификаторами из строк `FAILED путь::тест` (`agent/sandbox.failed_test_ids`), в том же рабочем каталоге. Перезапуска нет, если команда не pytest, первый прогон зелёный, оборвался по таймауту или остановлен, упало больше пяти или есть ошибки сбора. Перезапуск не нужен и когда число идентификаторов не равно числу упавших в сводке (`flaky.rerun_plan`). Вывод второго прогона всегда идёт в `output.log` (если перезапуск был), между прогонами — заголовок с числом перезапущенных (`flaky.RERUN_HEADER`); junit первого прогона читается до перезапуска и удаляется перед ним, поэтому в лог junit.xml и в отчёт идёт первый прогон, а `merge` сравнивает имена junit (`a/b.py::X::t[p]`) с именами из строк FAILED первого прогона (`flaky.test_key`, `flaky._failed_line_failures`). Второй прогон считается доказательством только если passed + failed в нём равно числу перезапущенных и нет ошибок и пропусков (`flaky._usable_rerun_report`), иначе остаётся первый результат с `flaky: []`; исключение runner при перезапуске тоже оставляет первый результат (`TestWorker._run_job`). Имя в `flaky` берётся целиком из строки `FAILED`, а `summary.flaky` есть всегда. Прошедшие со второго раза уходят в поле `flaky` (`protocol.PAYLOAD_FLAKY`, `protocol.SUMMARY_FLAKY`), упавшие оба раза остаются в `failures`; `exit_code` 0, если со второго раза прошли все. Хаб проверяет `flaky` так же, как `failures` (`hub/queue.py:_test_result`, ошибка `test_done_flaky`), и отдаёт поле как есть в `devlab_test` и `devlab_status`; старый исполнитель поля не шлёт — ответ прежний.

## 2026-12-29: devlab_status показывает, идёт ли задание

`mcp_jobs.status` для идущего задания агента (`STATUS_RUNNING`, `JOB_KIND_AGENT`) дополняет ответ
полями `activity` и `idle_s` (`hub/job_activity.py`, `running_agent_activity`, `idle_seconds`):
последний шаг — это `started` задания, последнее не-`stalled` сообщение (`messages`) или
`job_progress.changed` (`hub/queue_observe.py`, `job_news`, тот же запрос у `flag_stalled`),
а `idle_s` = `now - last_news`, не меньше нуля. Порядок активностей: `executor_silent` (нет живых данных дольше
`hub/store.HEARTBEAT_FRESH_S`) > `model_wait`/`finish_tests` (свежая фаза: `job_live.changed` не
старше `started`) > `stalled` (последнее `stalled`-сообщение новее последнего шага) > `quiet`
(`idle_s >= hub/job_activity.QUIET_S`) > `working`. Поля не добавляются test-заданиям и заданиям
не в `running`; `idle_s` входит в `protocol.PROGRESS_COUNTER_FIELDS`, а `activity` — в отпечаток
`devlab_status`, так что смена активности снимает `unchanged`, а рост `idle_s` его оставляет.
При `unchanged: true` подсказка — `hub/poll_memory.running_note` ("статус тот же, задание …").

Параметр `peek=true` (`protocol.FIELD_PEEK`) отдаёт тот же вид без обращения к
`HubStore.poll_memory`: ответ `nodectl devlab wait` не должен сбивать подсказку следующему
вызову клиента из чата. Живые данные задания (`hub/queue_observe.py`, `live_views`,
`live_changed_at`) читаются один раз на вызов `mcp_jobs.status` и передаются в `running_activity`.

# Задания из чата без git: devlab_branches, devlab_base, devlab_file, devlab_diff

2026-12-18. Клиенту без git (чат) нечем было создать `base/<имя>`, а `devlab_submit` без готовой ветки отказывал советом `git push`. Теперь:

- `devlab_branches project [prefix] [limit]` (`mcp_repos.branches`) — ветки хаба свежими сверху (`wip/`, `test/`, `archive/` скрыты, пока не задан `prefix`) и ветки/теги основного репозитория (`upstream`: `main`/`master`, теги от новых к старым, остальные ветки; `null`, если он не настроен).
- `devlab_base project name from_ref` (`mcp_repos.base`) — ставит `base/<name>` на коммит `from_ref`: сначала ветка хаба, затем `git fetch` ветки или тега из основного репозитория (`repos.fetch_upstream`). Существующая база передвигается, прежний коммит в `previous_sha`.
- Отказ `devlab_submit` по отсутствующей ветке называет оба инструмента.
- Приёмка из чата: `devlab_file project ref path [start_line] [max_lines]` (`mcp_repos.read_file`) читает файл ветки хаба (план архитектора, код агента), `devlab_diff project ref base [paths] [max_chars]` (`mcp_repos.show_diff`) отдаёт `git diff --stat` и дифф `base...ref`, обрезанный по `max_chars` (`truncated`).

Основной репозиторий проекта задаётся в `[devlab_hub]` (путь или URL, который читает `git` на ноде хаба):

```toml
[devlab_hub.upstreams]
my-project = "/srv/git/my-project"
```

Токену с явным списком инструментов новые имена нужно выдать заново (`revoke_token`, `issue_token`).

# Язык описаний инструментов

2026-12-18. Тексты, которые MCP отдаёт модели (`instructions`, описания инструментов и полей, ресурсы), лежат каталогами `hub/resources/tools.en.toml` и `tools.ru.toml` с одинаковыми ключами (`hub/tool_texts.py`, `ToolTexts`); числа пределов подставляются из `mcp_texts.TEXT_VALUES`. Английский — основной: локальные модели надёжнее следуют английским инструкциям; русский — копия для людей и для `tools_lang = "ru"`. Ресурсы: `usage.en.md`, `task-template.en.md` и русские `usage.md`, `task-template.md` (их же читают агенты, `task_template.py`). `devlab_guide` читает `devlab_guide.<язык>.md` из `content_dir`. Заголовки разделов task.md и ошибки хаба остаются русскими.

```toml
[devlab_hub]
tools_lang = "en"
```

# Адрес служб devlab

Службы `devlab_hub` и `devlab_models` слушают адрес, который выбирается при старте:

- `bind_host` — адрес задан явно, он и используется;
- `address_command` — если `bind_host` пуст, служба запускает эту команду (список аргументов) и берёт первое слово первой непустой строки её вывода.

Если адрес не задан ни так, ни так, команда завершилась с ошибкой или ничего не вывела, служба не стартует и пишет причину.

```toml
[devlab_hub]
address_command = ["my-address-tool", "--ipv4"]

[devlab_models]
bind_host = "10.0.0.5"
```

## Тишина видеокарты

### 2026-12-10

Тишина GPU живёт в таблице `state` базы хаба (`hub/store.py`, `HubStore.get_state`,
`HubStore.update_state`), ключ `gpu_silence` (`silence.py`, `GPU_SILENCE_KEY`), а не в памяти
процесса: `hub/app.py`, `run_hub` даёт `SilenceService(store)` и будильнику, и HTTP-приложению.
Значение — JSON `SilenceState` (`until`, `started_at`, `set_by`); `until: null` — тишина без срока,
пустая запись — тишины нет. Просроченную тишину `SilenceService.load` не отдаёт, так что рестарт
не оживляет её и не снимает.

Включение и снятие:

- HTTP, роль `client`: `GET api/silence` — `{silence: null}` или `{silence: {until}}`,
  `POST api/silence` с `{minutes}` либо `{off: true}` (`hub/http.py`, `show_silence`,
  `set_silence`, путь `protocol.HTTP_SILENCE_PATH`);
- действие роя `silence` с параметрами `minutes`/`off` (`hub/service.py`, `SILENCE_ACTION`,
  `HubService._silence`).

Срок проверяет `silence.silence_period` (от 1 минуты, иначе `HubError`), наружу отдают
`silence.silence_view`. При тишине исполнитель в `claim` (`hub/executor_api.py`) и в heartbeat
не получает работу для локальных моделей; облачные модели при тишине выдаются как раньше.
Исполнитель снимает в strata только свою тишину: `executor/silence_relay.py`, `SilenceRelay.push`
при `null` читает `/v1/switch/status` и оставляет чужую (ручную) тишину strata.

## Ящик сообщений и ошибки хаба

### 2026-12-18

`devlab_inbox` по умолчанию отдаёт только непрочитанные сообщения клиента и помечает их
прочитанными. Фильтры: `job_id`, `kinds`, `after`/`before` (ISO-даты); историю можно
получить через `unread=false`. События `started`/`step_done` и логи тестов (tail) в ящик
не попадают, строки укорочены, `failures` не больше 10. `devlab_ack` обычно не нужен.

Вопрос задания (`question`) и причина провала (`reason`) видны прямо в `devlab_status` и
`devlab_list`, читать ящик ради них не надо.

Ошибки хаба (`HubError`) хранят ключ каталога и значения (`hub/tool_texts.py`, `Phrase`/`Phrases`).
MCP отдаёт их на языке `tools_lang` из `resources/tools.<lang>.toml`, раздел `[errors]`;
`str(HubError)` — русский текст для логов и Telegram.

## Защита от опроса

### 2026-12-20

Модель в чате могла вызывать `devlab_status` и `devlab_inbox` десятки раз подряд. Теперь хаб помнит
в памяти процесса отпечаток последнего ответа по ключу клиент + инструмент + аргументы
(`hub/poll_memory.py`, `PollMemory.mark`, до 1024 ключей, старые вытесняются; `HubStore.poll_memory`).
Если тот же клиент повторяет тот же вызов и ответ не изменился, в нём появляются `"unchanged": true`
и короткая подсказка `note` (не опрашивать, ждать событие или закончить ответ). Счётчики прогресса
(`protocol.PROGRESS_COUNTER_FIELDS`: `active_s`, `tokens`, `cost_usd`, живые поля) в отпечаток `devlab_status`
не входят, иначе бегущее задание всегда выглядело бы изменившимся. Долгого ожидания нет.

## 2026-12-22: хаб пишет в чат Open WebUI

Настройки `[devlab_hub]` (`config.py`, `DevlabHubConfig`): `webui_url`, `webui_token`, `webui_model`,
по умолчанию пустые. Отправка в чат — `hub/webui.py`, `WebUiClient.send(chat_id, event_id, text)`:
при пустом `webui_url` не отправляет ничего; иначе ставит фоновую задачу `WebUiClient._deliver`
и сразу возвращает `True`, так что очередь заданий и эпики не ждут чат. Задача читает
`GET /api/v1/chats/<chat_id>`, берёт `chat.history.currentId` как `parent_id` и шлёт
`POST /api/chat/completions` с телом из ровно восьми ключей: `id = <новый uuid4>`, `model`,
`stream = true`, `chat_id`, `parent_id`, `session_id = "devlab:<event_id>"`,
`messages = [{"role": "user", "content": <текст>}]`
и `user_message = {id: <новый uuid4>, parentId: parent_id, role: "user", content: <текст>}` —
такой вид Open WebUI 0.14.0 показывает в чате. `id` — идентификатор ответа модели, он свой у каждого
события и не совпадает с `user_message.id`; без него Open WebUI 0.14.0 отвергает событие с HTTP 409. Bearer-токен идёт в обоих запросах, новый чат не
создаётся, тело ответа (поток) не читается. Ошибки `WebUiClient._deliver` только логируются, а
`WebUiClient.close` дождётся всех поставленных задач (`_delivery_tasks`) и закрывает сессию.

## 2026-12-22: Watching-чат получает статусы и ревью без опроса

Задание в `waiting_owner`, `failed`, `stopped` или `done` и записанное ревью пишутся в чат Open WebUI,
который смотрит на задание или на эпик этого задания. Отправкой ведёт `hub/watch_push.py`:
`HubWatchPush.on_job(job_id, status, reason)` и `HubWatchPush.on_review(job_id, verdict)` берут чаты у
`hub/watch.py`, `HubWatch.epic_of_job` (эпик задания) и `HubWatch.watchers`, текст начинается с
`[devlab] <job_id>:`. Идентификатор события — `job:<job_id>:<status>` или `review:<job_id>:<verdict>`,
он уходит в `WebUiClient.send` как `session_id`, поэтому повтор того же события Open WebUI не удваивает.
Подписка на эпик покрывает его задачи, отписка снимает и их.

## 2026-12-22: готовый эпик доходит до чата, который на него смотрит

Когда эпик переходит в `done` (`hub/epics.py`, `HubEpics._advance_final_run` после зелёного финального
прогона), хаб пишет в чат Open WebUI сообщение `[devlab] <epic_id>: эпик готов` с идентификатором
события `epic:<epic_id>:done`. Отправкой ведёт `hub/watch_push.py`, `HubWatchPush.on_epic_done`,
а список чатов берёт `hub/watch.py`, `HubWatch.epic_watchers` — только подписки на сам id эпика и
только пока эпик стоит в статусе `protocol.EPIC_DONE`, поэтому остановленный эпик ничего не шлёт.
Сообщение уходит один раз: `event_id` стабилен, а `_advance` при статусе `done` сразу выходит.
Сбой отправки (`False` или исключение) не роняет эпик: ошибка логируется в `HubWatchPush._notify`
и в `HubEpics._announce_done`, статус эпика остаётся записанным.

Очередь держит отправителя: `hub/queue_events.py`, `QueueEvents.attach_chat_sender` (собирает `HubWatchPush`),
`QueueEvents.push_watch` и `QueueEvents.push_review` вызываются **после** коммита изменения статуса
(`HubQueue.post_from_executor`, `HubQueue.post_from_client` для `MSG_STOP`,
`QueueReviews.add_review` из `hub/queue_reviews.py`) и задержку коммита не вносят.
Сбой или `False` от `send` не роняет задание: ошибка логируется, статус остаётся записанным.
Отправитель собирает `hub/app.py`, `run_hub`, из `[devlab_hub]` (`webui_url`, `webui_token`,
`webui_model`); при пустом `webui_url` `WebUiClient.send` не отправляет ничего.

## 2026-12-22: devlab_watch и devlab_unwatch — подписка чата из MCP

Чат Open WebUI сам записывается на события: `devlab_watch chat_id ids` (`mcp_inbox.watch`) и
`devlab_unwatch chat_id ids` (`mcp_inbox.unwatch`). Пустой `ids` — ошибка `watch_ids_empty`.
Оба возвращают `{"watching": [...]}` — id, на которые чат подписан после вызова; список берёт
`hub/store.py`, `HubStore.watching` (SQL `WATCHING_SQL`). Подписки хранит `hub/watch.py`, `HubWatch`,
через `hub/store.py`, `HubStore.watches`: подписка на эпик покрывает его задания, отписка эпика
снимает и их. Описания инструментов — `resources/tools.en.toml` и `tools.ru.toml`.

## 2026-12-20: хуки pre-receive переписываются при старте

Хук `pre-receive` в голых репо хаба запускает `sa_home_devlab.hub.refpolicy` тем python, которым
хаб завёл репо. После смены окружения (удалили старый venv) хук падал с «not found», хаб отвергал
любую отправку, и задание вставало: исполнитель без конца повторял push `wip/<id>`, вопрос агента
не доходил. Теперь `repos.refresh_hooks` при старте хаба переписывает устаревшие и пропавшие хуки
под текущий python и пишет в журнал, какие репо поправил.

## 2026-12-22: защита БД хаба, резервные копии и core.fsync

- `hub/store.py`, `HubStore.open` открывает `hub.sqlite` с `synchronous="FULL"` и `quick_check=True`
  (проверка целостности до включения WAL). Отдельная `wake.sqlite` в `sa-home-devlab` не используется
  (`hub/app.py` держит `MemoryWakeCache`).
- При провале `quick_check` на старте `hub/app.py`, `run_hub` отправляет одно событие
  `protocol.EVENT_HUB_DB_CORRUPT` (`devlab_hub_db_corrupt`): через `ctx.broadcast`, либо через
  временный `ProtoServer` на `cfg.socket`, если передан `ctx.node_socket`. При доставке (`sent > 0`)
  рядом с БД атомарно пишется маркер дедупликации `hub.corrupt.notified`, чтобы повторные рестарты
  не спамили владельцу. Бот (`bot/spec.py`, `bot/notify.py`, `render_db_corrupt`) пересылает
  оповещение владельцам с командой восстановления. Успешный `store.open()` снимает маркер.
- Резервные копии: `sqlite_backup.py` (без внешних зависимостей) и обёртка `hub/backup.py`.
  Настройки `[devlab_hub]` (`config.py`, `DevlabHubConfig`): `backup_dir` (по умолчанию
  `<data_dir>/backups`), `backup_interval_s` (`3600.0`, `0` отключает цикл), `backup_keep` (`48` —
  двое суток почасовых снимков). Копии снимаются через `sqlite3.backup()`, переводятся в
  `PRAGMA journal_mode=DELETE`, синхронизируются `fsync`, проверяются `PRAGMA quick_check` через
  `?mode=ro&immutable=1` и ротируются по числу поколений.
- Блокировка и восстановление: работающий `run_hub` держит `fcntl.flock`-блокировку на
  `<data_dir>/hub.lock` (освобождается после закрытия БД или при ошибке старта). Команда
  `nodectl devlab restore-backup [путь_к_снимку]` (`ctl.py`) берёт ту же блокировку (не зависит от
  текущего рабочего каталога и пути к сокету) и отказывает, пока хаб запущен. Она проверяет снимок
  до замены, переносит битую БД в `hub.sqlite.corrupt.<utc>`, удаляет устаревшие `-wal`/`-shm`,
  кладёт проверенный снимок и снимает `hub.corrupt.notified`.
  Порядок: `nodectl stop devlab_hub && nodectl devlab restore-backup && nodectl start devlab_hub`.
- Откат: код до шага 1.1c полностью совместим и с рабочей БД, и со снимками (схема остаётся `v2`,
  снимки — обычные файлы SQLite в `journal_mode=DELETE`).
- Голые git-репозитории: в `hub/repos.py`, `REPO_CONFIG` добавлено
  `"core.fsync": "objects,derived-metadata,reference"`. На старте хаба `repos.ensure_repo_config`
  дописывает недостающие настройки в существующие репозитории. Проверка `repos.fsck_all`
  (`git fsck --connectivity-only`) запускается фоновой задачей `hub/app.py`, `fsck_loop` уже после
  поднятия HTTP (задержка 5 мин, не чаще раза в сутки по отметке `<data_dir>/git.fsck.last`,
  приоритет `ionice -c3` / `nice -n 19` при наличии, таймаут 15 мин). Таймаут пишется как `WARNING`
  и не считается повреждением; при реальных повреждениях пишется `ERROR` и уходит одно событие
  `protocol.EVENT_HUB_GIT_CORRUPT` (`devlab_hub_git_corrupt`) владельцам (`bot/notify.py`,
  `render_git_corrupt`).

## 2026-12-24: задание-ревью с compare_ref

`devlab_submit(..., compare_ref=...)` (`hub/mcp_jobs.py:submit`) и
`hub/queue.py:HubQueue.submit` принимают необязательный параметр `compare_ref`, который
сохраняется в параметрах задания под ключом `protocol.PARAM_COMPARE_REF` (`"compare_ref"`).
При постановке значение обрезается через `strip()`; пустое не сохраняется.

- В `hub/mcp_jobs.py:submit` непустой `compare_ref` проверяется как ветка хаба: отвергается `..`,
  вызывается `check_ref_name(compare_ref, "compare_ref")` (ошибка `ref_name_invalid`), а если проект
  уже зарегистрирован в хабе — `repos.branch_exists(...)` (ошибка `ref_missing`).
- В `hub/queue.py:HubQueue.submit` непустой `compare_ref` проверяется так же: отвергаются значения,
  начинающиеся с `-`, содержащие `..` или не совпадающие с `BRANCH_TAIL_RE` (ошибка
  `ref_name_invalid`).
- На стороне исполнителя `executor/agent_job_setup.py:prepare_review_diff` материализует
  унифицированный дифф относительно базового коммита задания (`compare_ref...<base>`) в
  `<protocol.REVIEW_DIFF_DIR>/<job_id>.diff` (`plans/review/<job_id>.diff`) одновременно в рабочей
  копии и в baseline, добавляет путь в `info/exclude`, чтобы `diff()` оставался пустым и файл диффа
  никогда не попадал в коммит, и сохраняет его при возобновлении задания (`agent_job_setup.py`).

## Устройство MCP-инструментов (2026-12-27)

Реестр `hub/mcp_tools.py` хранит порядок `TOOLS`, `TOOLS_BY_NAME`, `visible_tools`, ресурсы и `guide`.
Обработчики лежат по областям: `hub/mcp_jobs.py` (submit, test, ask, list, status, resume, stop, review),
`hub/mcp_epics.py`, `hub/mcp_inbox.py` (inbox, ack, send, answer, watch), `hub/mcp_repos.py` (project_*,
branches, base, read_file, show_diff). Общее: `hub/mcp_core.py` (`Context`, `Param`, `Tool`,
`check_ref_name`), `hub/mcp_limits.py` (пределы), `hub/mcp_texts.py` (`tool_texts`, `error_text`,
`model_warnings`), `hub/mcp_views.py` (`job_view`, `live_fields`, `status_message`). Области не
импортируют реестр. Тесты разложены так же: `tests/unit/test_devlab_hub_mcp*.py`, общие фикстуры и помощники в
`tests/unit/support/hub_mcp_env.py`.

## 2026-12-29: финальный прогон тестов эпика

Зона: `hub/epic_final.py` (решение по итогу прогона, текст задачи починки), `hub/epics.py`
(`_advance_final_run`), `hub/schema.py` (версия 3), `hub/watch.py`, `hub/queue_events.py`.

- Когда приняты все задачи, хаб ставит тестовое задание без `cmd` и `args` (полный набор проекта) на
  `epic/<id>` от имени клиента эпика. Эпик остаётся `running`; в `devlab_epic` поле `final_run`:
  `job_id`, `job_status`, `fix_rounds`, `failures`, `flaky`.
- Код 0 — эпик `done`; `flaky` остаётся в `final_run`.
- Код 1 или 2 со списком упавших — в эпик добавляется одна задача разработчику с именами тестов и первой
  строкой причины. Модель и профиль — от последней задачи не тестера, файлы тестеров эпика закрыты. После
  её сдачи прогон повторяется, не больше `EPIC_MAX_FINAL_FIX_ROUNDS` кругов.
- Другой код (таймаут, убитый процесс), код 1 без списка упавших, `failed`, `stopped` и исчерпанные круги —
  `waiting_owner` с причиной и `epic_waiting` в ящике. `devlab_epic_resume` ставит новый прогон и обнуляет
  круги; можно вернуть в очередь и само тестовое задание.
- Задание прогона и запись о нём в эпике (`final_job_id`) пишутся одной транзакцией, так же задача починки,
  поэтому перезапуск хаба не ставит второй прогон и не теряет итог.
- Новый итог уже принятой задачи во время прогона останавливает его и ставит новый.
- События шины: level low теперь у `test_done` зелёного финального прогона, а не у `done` последней задачи.
- Откат на прежний код: он отказывает схеме версии 3. Лишние колонки ему не мешают, достаточно
  `PRAGMA user_version = 2` при остановленном хабе.
