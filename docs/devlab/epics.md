# Эпики (`epics`)

Эпик — оркестрируемый хабом план из нескольких связанных агентских заданий (до 40), выполняемых последовательно в общую git-ветку `epic/<id>` с автоматической проверкой графа зависимостей, передачей красных тестов от тестера к разработчику, блокировкой тестовых файлов, автоэскалацией проблем на агента `architect-answer` и финальным полным прогоном тестов с кругами автопочинки.

Реализация распределена по шести модулям хаба:

- `src/sa_home_devlab/hub/epics.py` — оркестратор `HubEpics` (подписан на события очереди через `queue.events.observers.append(self.sync)`), модели `Epic` и `EpicTask`;
- `src/sa_home_devlab/hub/epic_plan.py` — валидатор плана `check_plan`, вычисление `later_test_files`, `tester_locked_files`, `open_returned_test`, `parse_red_tests`, `red_tests_note` и `neighbors_note`;
- `src/sa_home_devlab/hub/epic_reactions.py` — чистый конечный автомат реакций `decide(ReactionInput) -> tuple[ReactionAction, ...]`;
- `src/sa_home_devlab/hub/epic_final.py` — оценка финального прогона `judge(FinalRun) -> FinalVerdict` (`FinalPending` / `FinalGreen` / `FinalFix` / `FinalWait`), сборка задачи починки `fix_task_text` и поиск затронутых тестовых файлов `failed_test_files`;
- `src/sa_home_devlab/hub/tests_layout.py` — предикат `in_tests_dir` (распознаёт `tests/` в корне и в плагинах `plugins/*/tests/`, исключая `ref/`);
- `src/sa_home_devlab/hub/mcp_epics.py` — MCP-обработчики `devlab_epic_submit` (с поддержкой советчика `advice_id`/`advice_reply`), `devlab_epic`, `devlab_epic_resume`, `devlab_epic_stop`, `devlab_epic_delete`.

## 2027-01-02: задачи с `review` ждут одобрения владельца

Задача плана может нести поле `review` (`protocol.EPIC_TASK_KEYS`, `epic_plan.PlanTask.review`, колонка `epic_tasks.review`, поле `review` в `HubEpics.view`; схема БД v5, `_migrate_v4_to_v5` даёт колонку с `review = 0`). Не-булево значение отклоняет план причиной `task_review_flag` (`parse_tasks`).

Когда задание текущей задачи `done`, а у задачи `review`, `HubEpics._advance` не сливает ветку: `HubEpics._waiting_review` находит такое задание и `_wait` ставит эпик в `waiting_owner` с текстом `epic_plan.review_wait_question` и одним сообщением `MSG_EPIC_WAITING`; `resume_all()` после перезапуска хаба ничего не меняет (`_wait` сверяет статус и вопрос).

`HubEpics.resume(epic_id, approve="")` и `mcp_epics.epic_resume(ctx, id, approve="")`: `approve` — номер ждущего задания. Если он совпадает, `_merge` сливает ветку и `resume` продолжается как обычно (следующая задача получает задание, у последней стартует финальный прогон); при конфликте слияния `_merge` ставит эпик в `waiting_owner` с вопросом о неудачном слиянии и `resume` сразу возвращает этот статус, не трогая вопрос и не отправляя второго сообщения; без `approve` эпик остаётся `waiting_owner` с тем же вопросом; иначе `HubError` `epic_approve_wrong` (называет заданное задание и то, что ждёт одобрения, либо ключ каталога `epic_approve_none` — «нет задания, ждущего одобрения»), состояние не меняется. Возврат задания через `devlab_resume` работает как обычно: эпик снова `running`, а после новой сдачи ждёт одобрения заново (`_waiting_review` смотрит на статус задания `done` и `outcome` задачи).

## Структура плана и валидация (`check_plan`)

При вызове `devlab_epic_submit(project, base_branch, tasks, replaces="", notes="", priority=0, advice_id="", advice_reply="")` хаб разбирает список `tasks` (`parse_tasks`) и валидирует его функцией `HubEpics.checked_tasks` → `epic_plan.check_plan` до вызова советчика, создания ветки и записей в БД:

| Проверка | Условие |
|---|---|
| Число задач | От `1` до `protocol.EPIC_MAX_TASKS = 40` |
| Обязательные поля элемента | `title`, `goal`, `bounds`, `model`, `paths` (опционально `example`, `sources`, `profile` [по умолчанию `executor`], `depends_on` [список индексов `int`]; устаревшее поле `task` запрещено) |
| Длина собранного текста задачи | Не более `protocol.TASK_LONG_CHARS = 1500` символов для каждой задачи |
| Пути (`paths`) | Непустой список относительных путей без `/` в начале и без `..` |
| Граф зависимостей (`depends_on`) | Все индексы в `0..len(tasks)-1`, запрещены ссылки вперёд (`dep > i`) и циклы (`_in_cycle`) |
| Конфликты тестовых файлов (`_test_reasons`) | Файлы вида `test_*.py` в каталоге `tests/` (корневом или в плагинах `plugins/*/tests/`, кроме `ref/` — `tests_layout.in_tests_dir`) не могут делиться по базовому имени между двумя разными задачами плана и не могут конфликтовать по имени с существующим тестовым файлом по другому пути на `base_branch` (`repos.tests_listing`) |
| Базовая ветка | `base_branch` должна начинаться с `base/`, `agent/` или `epic/` и существовать в bare-репозитории проекта |
| Приоритет | `priority` — целое число (по умолчанию `0`), наследуется всеми заданиями эпика |

### Параметры `notes` и `replaces`

- **`notes`** — контекст и намерение владельца. Наличие непустого `notes` включает автоматический цикл эскалации `architect-answer`. При переходе эпика в терминальные статусы `done` или `stopped` поле `notes` очищается (`_set_epic`).
- **`replaces`** — идентификатор предыдущего эпика, который заменяется новым планом. `mcp_epics.epic_submit` переносит `notes` из прежнего эпика (если новые `notes` не переданы), собирает ещё не озеленённые красные тесты завершённых тестеров (`collect_carried_red` → сохраняется в `epics.carried_red`), создаёт новый эпик и удаляет старый (`epics.delete`).

## Последовательное выполнение и слияние в `epic/<id>`

При старте `HubEpics.submit` создаёт ветку `epic/<id>` от `base_branch` и сразу вызывает `_advance(epic_id)`. Все операции над состоянием эпика сериализуются `self._lock`.

```mermaid
flowchart TD
    START["devlab_epic_submit -> epic/ID"] --> PICK["Выбрать первую задачу с outcome != done"]
    PICK -->|"Все done"| FINAL["Финальный полный прогон тестов на epic/ID"]
    FINAL -->|"exit_code = 0"| DONE["Статус epic = done + Open WebUI push"]
    FINAL -->|"exit_code 1/2 + failures и fix_rounds < 2"| FIX["Добавить задачу починки (фикс-раунд +1)"]
    FIX --> WAIT
    FINAL -->|"Сбой / таймаут / fix_rounds >= 2"| OWNER["epic = waiting_owner + MSG_EPIC_WAITING"]
    PICK -->|"job_id is None"| ENQ["Поставить agent-задание от epic/ID"]
    ENQ --> WAIT["Событие очереди -> HubEpics.sync(job_id)"]
    WAIT -->|"job = done"| MERGE["repos.merge_branch(agent/JOB -> epic/ID)"]
    MERGE -->|"Успех"| PICK
    MERGE -->|"Конфликт"| OWNER
    WAIT -->|"failed / stopped / waiting_owner"| REACT["epic_reactions.decide(...)"]
    REACT -->|"failures < 2"| RETRY["AutoResumeFailed (MSG_RESUME)"]
    REACT -->|"notes заданы и architect_answers < 2"| ARCH["SpawnArchitect (architect-answer)"]
    REACT -->|"Иначе или stop-crane"| OWNER
```

1. **Постановка задачи (`_enqueue`):**
   - Каждая задача эпика ставится с `base_branch = epic/<id>`, `priority = epic.priority` и параметрами:
     - `epic`, `epic_index`, `paths`;
     - `epic_skip_tests` — список тестовых файлов `test_*.py` (включая тесты плагинов), принадлежащих более поздним задачам или чужим (не входящим в транзитивные зависимости текущей и уже обслуженных задач) тестерам (`later_test_files`). В `FinishGuard` эти файлы исключаются флагами `--ignore=...`;
     - `epic_locked` — список всех путей из `paths` предыдущих задач с профилем `tester`, не входящих в `paths` текущей задачи (`tester_locked_files`). Исполнитель и `ToolBox` запрещают разработчику редактировать эти тесты, пока владелец или отвечающий явно не откроет путь через `devlab_resume(..., unlock=[...])`;
     - `epic_red_tests` — список красных тестов для озеленения.
   - Для задач с профилем `tester` в конец текста задачи добавляется `neighbors_note` (краткий обзор целей остальных задач эпика, чтобы тестер не выходил за рамки своей задачи).
2. **Слияние (`_merge`):**
   - После завершения задания в статусе `done` хаб сливает ветку `agent/<job_id>` в `epic/<id>` вызовом `repos.merge_branch` (fast-forward либо бескомпромиссный `git merge-tree --write-tree` + `commit-tree`).
   - При конфликте слияния эпик переводится в `waiting_owner` с уведомлением `MSG_EPIC_WAITING`.
   - Если уже закрытое и слитое задание эпика было позже возобновлено вручную и снова завершилось со статусом `done`, `_remerge` повторно сливает обновлённую ветку `agent/<job_id>` в `epic/<id>` и обновляет `commit_sha`; если в этот момент уже шёл финальный прогон, `_restart_final_run` останавливает его и запускает новый.
3. **Финальный полный прогон и завершение (`_advance_final_run`, `epic_final.py`):**
   - Когда все задачи плана получили `outcome == "done"`, хаб в одной транзакции ставит тестовое задание без `cmd` и `args` (полный набор тестов проекта) на ветку `epic/<id>` с `params.epic = epic_id` и записывает `epics.final_job_id` (схема SQLite v3+). Эпик остаётся `running`; в `devlab_epic` появляется поле `final_run` (`job_id`, `job_status`, `fix_rounds`, `failures`, `flaky`), а в сводке `owner_jobs` — заголовок `финальный прогон тестов`.
   - **`FinalGreen` (`exit_code == 0`):** эпик переходит в `done`, `HubWatchPush.on_epic_done` уведомляет чаты, `flaky` остаётся видимым в `final_run`, а в шине `level = low` получает именно `test_done` этого финального прогона (а не `done` последней задачи).
   - **`FinalFix` (`exit_code in {1, 2}`, непустые `failures`, `fix_rounds < EPIC_MAX_FINAL_FIX_ROUNDS = 2`):** в одной транзакции в `epic_tasks` добавляется одна задача разработчику (`fix_task_text`: список упавших тестов с первой строкой причины до 200 симв., строка `Проверка: <файлы>` от `failed_test_files`), модель и профиль берутся от последней не-тестерской задачи, файлы тестеров эпика закрыты (`epic_locked`), `final_job_id` сбрасывается и `final_fix_rounds` увеличивается на 1. После её сдачи и слияния прогон повторяется.
   - **`FinalWait` (таймаут, другой код возврата, код 1/2 без списка `failures`, `failed`, `stopped` или исчерпаны круги починки):** эпик переходит в `waiting_owner` с причиной и `MSG_EPIC_WAITING`. `devlab_epic_resume` сбрасывает завершённый `final_job_id` и `final_fix_rounds = 0` и запускает новый прогон (допускается также вернуть в очередь само тестовое задание — `_resume_final_wait` вернёт эпик в `running`).
   - Останов и удаление эпика (`_stop_current`) останавливают и активный `final_job_id`.

## Передача красных тестов (`tester` → разработчик)

Когда задача с профилем `tester` (`expect_red = true`) проходит `FinishGuard`, страж записывает имена упавших тестов в итог `MSG_DONE` под маркером `protocol.RED_TESTS_MARKER`:

```text
Красные тесты задания (ожидаемо, озеленить следующей задаче):
- tests/unit/test_feature.py::test_case
```

При постановке следующей не-тестерской задачи `_enqueue` собирает красные тесты из трёх источников:
- зависимых тестеров текущей задачи (`_red_tests_before` → `parse_red_tests`);
- незавершённых пар тестер→разработчик текущего эпика (`collect_carried_red`);
- перенесённых из заменённого эпика (`epic.carried_red`), отфильтровывая тесты уже переписанных в новом эпике файлов.

Тесты из файлов, которые задание пропускает (`later_test_files`), в список не попадают: их озеленяет более поздняя задача.

После возврата теста (`ТЕСТ НЕВЕРЕН`) тестер сообщает красные тесты только из файлов, которые прогнал. Поэтому `_red_tests_after_test_fix` оставляет из прежнего списка разработчика тесты файлов, которых исправление не касалось (`repos.changed_files`), добавляет новый отчёт тестера и записывает результат в `epic_red_tests` задания.

Итоговый список добавляется к тексту задания блоком `red_tests_note` с явным запретом менять эти тесты без вопроса.

## Автоповторы и цикл эскалации `architect-answer`

Все реакции на сбои и вопросы рассчитываются детерминированной функцией `epic_reactions.decide`:

### Автоматические повторы

- При первом провале задания (`status = failed`, `failures < EPIC_MAX_TASK_FAILURES`, где `EPIC_MAX_TASK_FAILURES = 2`) эпик увеличивает счётчик `failures`, не переходит в `waiting_owner`, а сразу отправляет `MSG_RESUME` (`AutoResumeFailed`) для повторной попытки.
- При достижении `2` провалов подряд либо при статусе `stopped` выполняется эскалация на архитектора (если разрешено) или останов на владельце (`WaitOwner`).
- Если задание вошло в `waiting_owner` из-за стоп-крана (`PAYLOAD_CRANE = true`), архитектор **не вызывается** — вопрос сразу поднимается владельцу.

### Цикл `architect-answer`

Условие запуска (`_can_spawn_architect`): `architect = True`, непустое `epic.notes`, `task.architect_answers < EPIC_MAX_ARCHITECT_ANSWERS` (`2`) и нет уже активного задания архитектора (`task.architect_job_id is None`).

Хаб ставит задание с профилем `architect-answer` (`_architect_job`) на ветку `wip/<job_id>` (если существует, иначе `epic/<id>`) на том же исполнителе. Модель берётся из настройки `devlab_hub.architect_model` (если задана, с `fallback = task.model`, чтобы при недоступности или `quota_ok = false` внешней модели задание не зависало), иначе используется `task.model`. В задание передаются:
- причину эскалации, `epic.notes`, список заголовков плана, текст текущей задачи и хвост журнала `steps.jsonl` (до 10 последних шагов / 80 строк / 3000 символов);
- блокировку всех тестовых файлов эпика (`epic_test_files`).

По завершении задания `architect-answer` (`_architect_done`) хаб разбирает первую строку `summary`:

| Префикс ответа | Действие хаба |
|---|---|
| `ОТВЕТ:` (`ANSWER_REPLY`) | Инкрементирует `architect_answers`. Если рабочее задание в `waiting_owner` — шлёт `MSG_ANSWER` с текстом ответа; если в `failed`/`stopped` — сбрасывает `outcome`/`failures` и шлёт `MSG_RESUME` с замечаниями |
| `ТЕСТ НЕВЕРЕН:` (`ANSWER_BAD_TEST`) | Находит зависимого тестера (`_tester_idx`). Останавливает текущее задание разработчика (`MSG_STOP`), собирает задачу тестера заново (`epic_plan.returned_test_task`): целью становится замечание, прежняя задача идёт следом как уже выполненная, прошлое замечание убирается; если в первой строке замечания назван тестовый файл `test_*.py`, отсутствующий в `paths` тестера, он добавляется в `paths` и в «Менять можно только». Заново ставит тестера в очередь и привязывает его `job_id` к `architect_job_id` разработчика. После успешного завершения тестера `ResumeAfterTestFix` (`_resume_after_test_fix`) автоматически возобновляет разработчика (`MSG_RESUME`) с обновлённым списком красных тестов новой версии (`red_tests_note`), а агент при открытии копии вливает обновлённую базу (`agent/repo.py:_take_base_updates`) |
| `НЕ ПОНИМАЮ:` (`ANSWER_UNKNOWN`) или иной текст / падение архитектора | Переводит эпик в `waiting_owner` и отправляет `MSG_EPIC_WAITING` с исходным вопросом работника и разбором архитектора |

При ручном возобновлении эпика (`devlab_epic_resume` или Telegram-кнопка) `HubEpics.resume` останавливает активное задание архитектора (если есть), сбрасывает `failures = 0` и возобновляет текущую незавершённую задачу (а если все задачи закрыты — сбрасывает завершённый финальный прогон и ставит его заново).
