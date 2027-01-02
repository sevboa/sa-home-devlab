# Задания типа `ask`

Тип задания `protocol.JOB_KIND_ASK` (`"ask"`) предназначен для одиночного обращения к модели через шлюз `devlab_models` без агентского цикла, git-зеркала и контейнера Podman.

## Постановка и получение ответа на хабе

Инструмент MCP `devlab_ask` (`src/sa_home_devlab/hub/mcp_jobs.py:ask`, подробнее о MCP-протоколе см. [hub.md](hub.md)) работает в двух режимах:

1. **Постановка нового запроса (`project`, `template`, `fields`, `model`, `wait=0`):**
   - Функция `filled_prompt(template, fields)` подставляет значения из словаря `fields` в плейсхолдеры вида `{\s*(\w+)\s*}` (при отсутствии нужного ключа возвращается ошибка `ask_field_missing`).
   - Проверяется, что `wait` находится в диапазоне `0..ASK_WAIT_MAX_S` (`600` с), а `model` присутствует среди моделей живых шлюзов (если каталог не пуст).
   - `HubQueue.submit_ask` (`hub/queue.py`) создаёт задание вида `ask` в таблице `jobs`: готовый промпт записывается в `job.task`, а заголовок `X-Devlab-Session` (если передан) сохраняется в `params.session`.
   - При `wait > 0` хаб ждёт перехода в терминальный статус через `QueueEvents.wait_terminal(job.id, wait)` и возвращает `{"job": ..., "answer": ...}`.
2. **Получение результата по `id`:**
   - При передаче параметра `id` хаб загружает задание с проверкой прав доступа (`ctx.job_owner()`) и извлекает ответ функцией `ask_answer` из поля `payload.text` последнего сообщения `MSG_DONE` (или `null`, если задание ещё не в статусе `done`).

## Выполнение на исполнителе

Задания `ask` обслуживает выделенный экземпляр `TestWorker` (`src/sa_home_devlab/executor/worker.py`, подробнее об исполнителе см. [executor.md](executor.md)), запускаемый в `executor/app.py:run_executor` с `kinds=(protocol.JOB_KIND_ASK,)` и собственным каталогом `<work_dir>/ask`: благодаря этому вопросы модели (включая советчика при постановке) не ждут окончания прогона тестов.

- В `TestWorker.handle` задания `JOB_KIND_ASK` направляются в ветку `TestWorker._answer`, минуя `ProjectMirror`, экспорт рабочей копии и `PodmanTestRunner`.
- `AskRunner.complete(job, fields)` (`src/sa_home_devlab/executor/ask.py`) использует общую фабрику `GatewayModels` (ту же, что и агентские слоты `AgentWorker`):
  - если `params["fields"]` непуст, подставляет поля через `filled_prompt`; при пустых `fields` (стандартный случай, так как хаб уже собрал промпт) передаёт `job.task` без изменений, чтобы фигурные скобки во фрагментах кода не воспринимались как шаблонные переменные;
  - отправляет одно сообщение `[{"role": "user", "content": prompt}]` без инструментов (`tools = []`) и возвращает `reply.content`; поля из `params["request_params"]` добавляются в тело запроса к шлюзу.
- Остановка (`MSG_STOP`) прерывает запрос к модели и сразу освобождает очередь вопросов.
- Исполнитель публикует ответ сообщением `MSG_DONE` с `payload = {"text": answer}`. Ошибки шлюза (`ModelError`) перехватываются в `TestWorker.handle` и публикуются как `MSG_FAILED` с текстом исключения (маскируя токен исполнителя).

## Советчик при постановке (`[devlab_hub.advisor]`)

`devlab_submit` (кроме `purpose = "bench"`) и `devlab_epic_submit` после всех проверок и до создания задания/эпика задают один `ask`-вопрос модели из `[devlab_hub.advisor]` (`src/sa_home_devlab/hub/task_advisor.py:TaskAdvisor.advise`, от служебного клиента `task-advisor`): в промпт включаются инструкция из `prompt_file`, текстовые файлы (`.md`, `.json`, `.toml`, `.txt`, суммарно до `SOURCE_CHARS_MAX = 40_000` символов) из раздела «Источники» на ветке `base_branch` и тексты самих задач.

- **Разбор ответа (`parse_answer`):** ожидается JSON с полями `defects` (`quote`, `why`, `fix`) и `verify`. Оставляется не более `MAX_ADVICES = 3` советов; совет, цитата `quote` которого (после нормализации пробелов и разметки) не найдена в показанном тексте, отбрасывается.
- **Есть советы:** задание/эпик не создаётся; возвращается `created: false`, `advice_id`, `advices`, `check_by_running` и подсказка `next` (`hub/mcp_advice.py:held_view`). Повторный вызов с `advice_id` и непустым `advice_reply` проверяет пару в журнале (`TaskAdvices.check_reply`), создаёт задание/эпик без нового вопроса и закрывает запись (`TaskAdvices.close`).
- **Советов нет:** задание/эпик создаётся сразу; `check_by_running` (утверждения из `verify`, которые автору стоит проверить запуском) возвращается в ответе и создание не блокирует.
- **Сбой или таймаут:** если модели нет в каталоге, `prompt_file` не читается, ответа нет за `wait_s` или JSON не разобран, задание создаётся с предупреждением `advice_absent` («без совета»), а висящий `ask` останавливается (`MSG_STOP`).
- **Отключение и область действия:** пустое поле `model` отключает советчика; задания `purpose = "bench"` и проекты вне списка `projects` идут без совета.
- **Журнал:** таблица SQLite `task_advices` (`src/sa_home_devlab/hub/task_advices.py`, схема v4) хранит показанные советы, ответ автора `reply` и созданный идентификатор `created_id`.

```toml
[devlab_hub.advisor]
model = "<алиас из devlab_models>"
projects = ["<проект>"]
prompt_file = "<путь к файлу промпта>"
wait_s = 45
request_params = { reasoning = { max_tokens = 1500 } }
```

`request_params` уходит в запрос к модели поверх настроек шлюза: предел размышлений нужен, чтобы ответ укладывался в `wait_s`.
