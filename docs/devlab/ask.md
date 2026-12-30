# docs/devlab/ask.md

Тип задания `ask` — один вопрос модели без агента, без песочницы и без git.

## Как ставится

Инструмент `devlab_ask` (`src/sa_home_devlab/hub/mcp_jobs.py`, `ask`) заполняет шаблон `template`
полям из `fields` (`filled_prompt`) и ставит задание через `HubQueue.submit_ask`
(`src/sa_home_devlab/hub/queue.py`): в очереди появляется задание `protocol.JOB_KIND_ASK` с текстом
`task` — уже готовым промптом, и моделью из `model`. `wait > 0` ждёт терминального статуса
(`QueueEvents.wait_terminal` из `hub/queue_events.py`, доступен как `HubQueue.events`), срок — `protocol.ASK_WAIT_MAX_S`; `id` возвращает ответ прежнего задания
ask (`ask_answer` берёт текст из сообщения `MSG_DONE`).

## Чем исполняется на ноде

Задания `ask` забирает отдельный `TestWorker` (`src/sa_home_devlab/executor/worker.py`) с
`kinds=(protocol.JOB_KIND_ASK,)` и своим каталогом `ask/`: вопрос не ждёт конца прогона тестов
(`executor/app.py`, `run_executor`).

- `TestWorker.handle` для `JOB_KIND_ASK` идёт в `TestWorker._answer`: поля шаблона
  (`TestWorker._ask_fields` читает `params["fields"]`) и сам промпт уходят в
  `AskRunner.complete`, ответ публикуется на хаб как `MSG_DONE` с `protocol.PAYLOAD_TEXT`
  — тот текст, который вернёт `devlab_ask`.
- Зеркало проекта, экспорт в рабочий каталог и контейнер не строятся: `ProjectMirror` и
  `TestRunner` в этой ветке не вызываются.
- `src/sa_home_devlab/executor/ask.py`, `AskRunner.complete` делает один вызов шлюза через
  `ModelFactory` (`src/sa_home_devlab/agent/model.py`) для модели задания и возвращает `content`
  ответа; ошибки шлюза — `ModelError` — поднимаются в `handle` и уходят как `MSG_FAILED`
  с текстом исключения.
- `AskRunner` собирается из тех же шлюзов, что и агентские слоты: `GatewayModels` в
  `src/sa_home_devlab/executor/app.py`, `run_executor`.

## Советчик при постановке

`devlab_submit` и `devlab_epic_submit` после всех проверок и до создания задают один вопрос модели
из `[devlab_hub.advisor]` (`hub/task_advisor.py`, `TaskAdvisor.advise`): промпт из `prompt_file`,
текстовые файлы из «Источников» в базе и сами задачи.

- Советы есть: задание не создаётся, ответ `created: false`, `advices` (не больше трёх, совет с
  цитатой не из показанного текста отбрасывается), `advice_id`. Повтор с `advice_id` и `advice_reply`
  создаёт задание без нового вопроса.
- Советов нет: задание создаётся сразу. `check_by_running` — утверждения, которые автору надо
  проверить запуском; сами они задание не держат.
- Модели нет в каталоге, ответа нет за `wait_s` или он не разобран: задание создаётся с
  предупреждением «без совета», оставшийся вопрос останавливается.
- Задания `purpose=bench` и проекты не из списка `projects` идут без совета. Пустая `model` выключает
  советчика.
- Журнал: таблица `task_advices` (`hub/task_advices.py`) — советы, ответ автора и что создано.

```toml
[devlab_hub.advisor]
model = "<имя из devlab_models>"
projects = ["<проект>"]
prompt_file = "<путь к промпту>"
wait_s = 45
```

## 2026-12-21: ask исполняется на ноде

Раньше задание `ask` ставилось хабом, но исполнитель его не забирал: в `claim_once` был только
тип `test`. Теперь оно исполняется там же:

- `src/sa_home_devlab/executor/ask.py` — новый модуль: `AskRunner` (один вызов шлюза,
  подстановка полей через `filled_prompt`) и `ASK_FIELDS_PARAM`.
- `src/sa_home_devlab/executor/worker.py` — `TestWorker.claim_once` запрашивает `test` и `ask`,
  `TestWorker.handle` ветвится на `TestWorker._answer` (без зеркала и песочницы),
  `TestWorker._ask_fields` достаёт `params["fields"]`. Исполнитель ask живёт в поле `ask_runner`
  `WorkerSettings` (оно же унаследовано `AgentSettings`), параметр `ask_runner` в конструкторе
  `TestWorker` только подменяет его.
- `src/sa_home_devlab/executor/app.py` — `run_executor` кладёт `AskRunner(models or gateways)`
  в `WorkerSettings`.
- Хаб ставит в `task` уже заполненный промпт и `fields` в задание не кладёт, поэтому `AskRunner.complete`
  без полей отдаёт `task` как есть: фигурные скобки в ответах-кусках кода не считаются полями шаблона.
