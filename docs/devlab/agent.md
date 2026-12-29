# docs/devlab/agent.md

## 2026-12-29: grep показывает код по имени, короткие source и outline, order_test по праву

Модель начинает с `grep` и редко зовёт граф кода, поэтому нужное добавлено в ответы. Основное — в `agent/script.py`.

- `grep(pattern)`, где `pattern` — имя функции, метода или класса проекта: `_show_definition` печатает код
  определения и до десяти мест вызова (вызовы раньше упоминаний). Возвращаемый список прежний. Одно имя за скрипт
  печатается один раз, все добавки скрипта — не больше `_GREP_ADDED_CHARS`; что не поместилось, заменено строкой
  с вызовом `source()`. Несколько определений — только места. Чтением до черновика добавка не считается.
- Имя без определения в проекте даёт прежний совет про граф; в проекте без файлов `.py` совета нет.
- `source(name)` класса длиннее `_CLASS_SOURCE_CHARS`: заголовок, поля, список методов и вызовы, которые дают один
  метод и весь код (`full=True`). Функции отдаются целиком, `replace_source()` прежний.
- `outline(path)`: `начало-конец: имя(параметры)`, вложенность отступом; `print()` ставит определение на строку.
- Граф разбирает только файлы, где есть искомое слово.
- `order_test` есть в описаниях (`tools_schemas.hidden_functions`) при `AgentSpec.order_test_enabled`: профиль с
  `require_verdict` или задание-ответ на вопрос (`answers_question`, из параметра `architect_answers`). Хаб
  перезапускает тест только по заказу из задания-ответа. В остальных заданиях вызов даёт отказ `ORDER_TEST_DENIED`, задание продолжается.

## 2026-12-29: размер запроса, хвост вызова, метки задачи, код по имени

- `agent/context.py`, `RequestSize`: размер следующего запроса — `tokens_in` последнего ответа плюс оценка
  добавленного после него; предел — окно минус ответ. Без `tokens_in` и сразу после сворачивания работает оценка
  по символам. Рассуждения в оценку не входят. `fold_old_results(..., crowded=True)` сворачивает и тогда, когда
  настоящий размер не помещается, а оценка ещё помещается.
- `agent/textmode.py`: `<tool_call>` или `<function=` сразу за закрывающими кавычками блока закрывает его, хвост
  отбрасывается. Ответ из одних `<function=имя(аргументы)>` выполняется как `print(имя(аргументы))`
  (`_parse_call_expressions`, проверка через `ast`).
- `agent/markup.py`, `agent/task_paths.py`, `hub/task_parts.py`: метки «Менять можно только» и «Проверка» понимаются
  и на английском: `**Only these may change:**`, `Check:`. Текст после списка файлов в строке проверки не читается.
- `agent/script.py`: `source(name)` показывает код определения, `replace_source(name, new)` заменяет его целиком,
  `outline(path)` даёт оглавление файла. Отступ нового кода подставляется, строки внутри многострочных литералов
  не сдвигаются.

## 2026-12-29: отбор тестов видит плагины, причины падений собраны вместе

Отбор при `scoped_tests = true` — `agent/scoped_tests.py:select_scoped_tests`, его зовёт
`FinishGuard._scoped_targets`. Раньше правка `plugins/<имя>/src` не запускала ни одного теста.

- Исходники: `src/`, `plugins/*/src/`; тесты: `tests/`, `plugins/*/tests/`.
- Код плагина или общий файл его тестов (`conftest.py`, `support`, данные) → все тесты плагина и
  тесты из других корней, которые импортируют изменённый модуль.
- Вспомогательный модуль тестов ведёт к тем, кто его импортирует, по цепочке; `conftest.py` — ко
  всем тестам своего каталога.
- Полный прогон: изменён код, а отбор пуст; не-`.py` файл в `src/` или `plugins/*/src/`; любой
  не-тестовый файл в `tests/`; `pyproject.toml`, `pytest.ini`, `setup.cfg`, `conftest.py` вне тестов
  плагина; сбой поиска. Правка только `docs/` тестов не запускает.
- Имя помощника ищется без учёта каталога, поэтому отбор может взять лишние тесты. Зависимость через
  другой модуль исходников (тест → модуль → изменённый модуль) не отслеживается.

Отчёт о падениях — `agent/pytest_failures.py:failure_report`, один для `ExecResult.failure_summary` и
для `run_tests()` в скрипте: исходник модуля вставляется в `PROLOGUE`, поэтому в нём только стандартная
библиотека. Причина берётся из строк `E` трассировки, а если их нет — из итоговой строки pytest, где она
часто обрезана по ширине. Порядок в лимите: имена, причины (200 знаков, при нехватке 80), хвост вывода.

## 2026-12-29: схлопывание текстовых вызовов и стоп-кран отказов в чтении

- `agent/loop_cranes.py:RepeatGuard.collapse_text_calls(messages)`: после настоящего вызова
  проходит по `messages` и убирает пары подряд — ответ `assistant` без `tool_calls`, а сразу за ним
  сообщение `user` с текстом, начинающимся с `TEXT_CALL_TEXT`. Без состояния Segment, поэтому пары
  уходят и после возобновления отрезка, и когда сворачивание заменило словари сообщений. Обычный
  текст с `CODE_NUDGE_TEXT` и его напоминание остаются.
- `agent/loop_cranes.py`: `READ_DENIAL_LIMIT = 6`, `READ_DENIAL_REASON` — стоп-кран
  `Crane.REPEAT` при 6 отказах в чтении подряд. Счётчик `Segment.read_denials` растёт в
  `AgentLoop._run_tool` при `outcome.denial`, начинающемся с `READ_DENIAL_HEAD` («Чтение не
  выполнено»), и обнуляется на правке файла (`outcome.mutating`) и на `run_tests()`
  (`outcome.green is not None`); удачные чтения счёт не сбрасывают.
- `RepeatGuard.denial_repeat` отказы в чтении пропускает: порог `max_repeats + REPEAT_TURNS` —
  только для остальных отказов.

## 2026-12-19: definition/callers/callees в скрипте агента

Агент в скрипте видит, где определено имя, кто его вызывает и что вызывает само определение.

- `src/sa_home_devlab/agent/script.py`, `definition`, `callers`, `callees` — `ast` по .py-файлам
  рабочего дерева на момент вызова: ни службы, ни сети, ни готового индекса. Правки `write()` и
  `edit()` в том же прогоне видны сразу, потому что обход идёт по `_walk()`, а не по снимку.
- Квалифед-имя всегда из пути файла, где стоит определение: `src/a.py` → `a`, `src/pkg/mod.py` →
  `pkg.mod`; префиксы `src/` и `tests/` в имени модуля не остаются (`_module_name`).
- `callers` разрешает вызовы через импорты файла и `self`/`cls` внутри класса (`_resolve_call`);
  вызов, который из `ast` не читается, в `callees` помечен `unresolved`.
- Ответы ограничены `SCRIPT_CODE_GRAPH_MAX_LINES` (ключ `max_graph_lines` в `_CONFIG`); несколько
  определений — строка «уточни: несколько определений», ни одного — «не найдено: <имя>».
- Описание трёх функций в `SCRIPT_API` и `src/sa_home_devlab/agent/prompt_en.py`, `SCRIPT_API_EN`:
  описания попадают в тексты инструментов через `api_stubs`.

## 2026-12-20: пометки в `callers`, сводка в `callees`, пропуск каталогов

`callers('add_local_service')` давал ноль, хотя в коде стоит `router.add_local_service(...)`:
`_resolve_call` знал только `self`/`cls`, импортированные имена и вызовы, поэтому агент при нуле
удалял нужную функцию.

- `callers` теперь добавляет к точным совпадениям `callers._caller_lines` две пометки: вызов через
  чужой объект — «путь:строка: <выражение>.<имя> (possible)», упоминание без вызова —
  «... (reference)». Узлы имён собирает `script._name_nodes`, которые `_file_graph` кладёт в
  `graph["names"]` с признаком «в позиции вызова».
- При нуле `callers` возвращает одну строку `CALLERS_INCOMPLETE` о том, что другие репо и
  динамические вызовы не проверены.
- `callees` не печатает каждую нераспознанную цель: счётчик `unresolved` сводится в одну строку
  «... N нераспозванных вызовов».
- Обход `_code_graph` пропускает каталоги `_GRAPH_SKIPPED_DIRS` (`build`, `dist`, `.venv`,
  `__pycache__`), иначе в выдачу попадали собранные копии и виртуальное окружение.
- Дубль `_SOURCE_ROOTS` после `callees` убран, осталось одно определение у `_module_name`.

## 2026-12-20: точность `callers` и кэш разбора

Проверка на живом репо: `callers('graph_memory.people.normalize_claim')` выдавал шесть строк
`(possible)`, хотя все эти вызовы импортом разрешались в `people.claims.normalize_claim`, а по
короткому имени вызовы двух одноимённых функций смешивались молча. Каждый вызов заново разбирал всё
репо: около 3 с на sa-home-node.

- Относительные импорты разрешаются от пакета файла (`_import_origin`), поэтому `from ..people.claims
  import x` даёт полное имя.
- `_target_matches`: вызов или упоминание, разрешённое в другое полное имя, в `callers` не попадает
  ни точным, ни `(possible)`; полные имена сравниваются по хвосту в обе стороны (`_dotted_match`).
- Несколько определений имени — последняя строка `callers` просит передать имя с модулем.
- `_cached_graph` держит разбор файла, пока его текст не изменился: правки `write()`/`edit()` видны
  сразу, повторные вызовы в сессии скрипта не разбирают файлы заново.
- Обход пропускает скрытые каталоги (`.claude`, `.venv` и т.п.).

## 2026-12-20: граф кода как основной поиск по коду

Агенты почти не звали граф: в журналах заданий десятки `grep` по именам и импортам, ни одного
`callers`. Та же модель с отдельным MCP-инструментом графа кода чаще всего спрашивает «кто вызывает» и
«кто импортирует модуль». Поэтому:

- `importers(module)` — строки импортов модуля, пакета или имени из него (хвост пути подходит,
  относительные импорты разрешены); `imports(module)` — что импортирует модуль.
- Имя модуля берётся от последнего каталога `src` в пути: `plugins/x/src/pkg/a.py` — `pkg.a`.
- `grep` по голому имени из кода один раз за прогон подсказывает `definition`/`callers`/`importers`.
- В описании инструмента выполнения и в роли исполнителя вопросы о коде отправлены к графу,
  `grep` — для текста.

## 2026-12-22: встроенный страж гигиены (hygiene)

Проверка комментариев, докстрингов, аннотаций `# WHY:` / `# INVARIANT:` и запрещённых слов
перенесена в пакет без внешних зависимостей и выполняется на стороне исполнителя.

- `src/sa_home_devlab/hygiene/checker.py`: разбор текста/байтов (`check_text`, `check_bytes`,
  `should_check_path`), обход путей (`check_paths`) и сравнение с базой (`diff_findings` по ключу
  `(path, code, message)` без номера строки; для `too_many_why` уменьшение или сохранение числа
  аннотаций относительно базы пропускается). Синтаксические ошибки, ошибки токенизации и не-UTF-8
  `.py`-файлы превращаются в нарушения вместо исключения.
- `src/sa_home_devlab/hygiene/cli.py`: запуск вручную `python -m sa_home_devlab.hygiene` с флагами
  `--public`, `--forbid-regex`, `--forbid-file`, `--forbid-hint`, `--max-why`, `--max-why-len`,
  `--exclude-part`, `--py-only`, `--stats-json`.
- `src/sa_home_devlab/executor/spec.py:HygieneSection` и `src/sa_home_devlab/agent/spec.py:HygieneSpec`:
  секция `[hygiene]` проекта с валидацией `forbid_regex`; регулярное выражение остаётся в приватной
  спецификации и в контейнер песочницы или текст отказа не попадает.
- `src/sa_home_devlab/agent/guard.py:FinishGuard._hygiene_failure`: вызывается из `_checks`
  (покрывает `verify`, `verify_green` и `verify_step`), читает только изменённые файлы песочницы и
  сравнивает нарушения с базой при непустом результате.

## 2026-12-24: адаптеры вызова моделей, разбор блока кода, plugins/*/src и allow_ask_owner

Выбор формата вызова кода вынесен из хардкода протокола в паспорт модели и адаптеры, разбор
текстовых ответов устойчив к тройным обратным кавычкам внутри строковых литералов и формату
`[TOOL_CALLS]...[ARGS]{json}`, скрипт видит пакеты из `plugins/*/src`, а профиль может отключать
`ask_owner`.

- `src/sa_home_devlab/agent/adapters.py`: протокол `CallAdapter` (`format_hint`,
  `prepare_request`, `parse_reply`), реализации `ToolCallAdapter` (`tool`), `TextCallAdapter`
  (`text`) и `BracketTextCallAdapter` (`text_bracket`), реестр `resolve_call_adapter` и обёртка
  `AdapterChat`. `BracketTextCallAdapter` разбирает блок кода, ответы `[TOOL_CALLS]...[ARGS]{json}`
  (включая вызов имени с аргументами из JSON-словаря) и резервный формат тегов вызова.
- `src/sa_home_devlab/config.py`: поле `DevlabModelConfig.call_adapter` (по умолчанию `tool`) и
  поля профиля `DevlabProfileConfig.call_adapter`, `protocol` и `allow_ask_owner` (по умолчанию
  `True`).
- `src/sa_home_devlab/models/gateway.py:Gateway.heartbeat_body` и
  `src/sa_home_devlab/hub/store.py:HubStore.models`: передача `call_adapter` в паспорте модели и
  проверка расхождения паспортов между шлюзами.
- `src/sa_home_devlab/executor/routing.py`: `CatalogEntry`, `ModelPassport` и `resolve_passport`
  пробрасывают `call_adapter` из каталога хаба.
- `src/sa_home_devlab/executor/agent_job_setup.py`: `effective_call_adapter` (для не-`code_mode`
  всегда `tool`, иначе `profile.call_adapter`, иначе не-дефолтный `call_adapter` модели из
  каталога, иначе устаревший `profile.protocol` как запасной вариант при дефолтном адаптере
  модели, иначе `tool`) и `resolve_adapter`, вызываемые до старта песочницы с переводом
  неизвестного имени в `ModelUnavailable`; в `AgentSpec` передаются `allow_ask_owner` и
  `call_adapter`; в `code_mode` чат оборачивается в `AdapterChat`, а в `build_system` передаётся
  `call_format` из `adapter.format_hint(spec.prompt_lang)`.
- `src/sa_home_devlab/agent/textmode.py`: `CODE_BLOCK`, `_extract_blocks` и `reply_code` проверяют
  кандидата через `ast.parse` и продолжают до следующей закрывающей ограды, если тройные обратные
  кавычки встретились внутри строкового литерала.
- `src/sa_home_devlab/agent/script.py`: `PROLOGUE` добавляет существующие каталоги `plugins/*/src`
  в `sys.path`; добавлен текст отказа `ASK_OWNER_PROFILE_DENIED`.
- `src/sa_home_devlab/agent/tools.py`: `ToolBox.ask_owner_enabled` скрывает `ask_owner` из схем
  инструментов (`tools_schemas.py`), описания `execute`, API скрипта и блокирует прямой вызов, когда
  `allow_ask_owner = false` (или при `expect_red`); `src/sa_home_devlab/agent/model.py:_prompt_lang`
  учитывает английские определения инструментов при выборе языка напоминания.

## Модули цикла и набора инструментов (2026-12-27)

Цикл агента и набор инструментов разложены по модулям композицией: главный класс держит
сотрудников и зовёт их методы.

- `agent/loop.py`: `AgentLoop` (шаг цикла, `run`, выполнение вызовов, стоп-краны по лимитам).
- `agent/loop_state.py`: `Crane`, `AgentStatus`, `AgentLimits`, `AgentResult`, `Segment`.
- `agent/loop_cranes.py`: `RepeatGuard` (повторы, почти-повторы, неизвестные инструменты,
  повторные отказы среды), `red_streak`, `output_shown`.
- `agent/loop_finish.py`: `Finisher` (`finish`, `step_done`, `check_step`, `ask`, `order_test`,
  закрытие открытых шагов) и тексты отказов и приёма финиша.
- `agent/loop_trace.py`: `LoopJournal` (записи трассы шагов и вызовов).
- `agent/tools.py`: `ToolBox` (определения инструментов, разбор вызовов-выражений, диспетчер).
- `agent/tools_base.py`: имена инструментов, `ToolError`, `ToolOutcome`, `ControlRequest`, `argument`.
- `agent/tools_schemas.py`: схемы инструментов и описания `execute` по языкам и стилям.
- `agent/tools_fs.py`: `FileTools` (список, чтение, поиск, правка, запись файлов).
- `agent/tools_exec.py`: `CommandTools` (команды и узкий прогон тестов), `without_xdist`.
- `agent/tools_script.py`: `ScriptRunner` (`execute`, `search`, настройка процесса скрипта).
- `agent/tools_host.py`: `HostCalls` (ответы хоста на вызовы из скрипта: заметки, чтения, diff,
  проверки комментариев).

## 2026-12-29: нестабильные тесты в принятом финише

Принятый финиш терял имена тестов, которые красны целиком и зелёные при отдельном прогоне.

- `agent/guard.py`: `FinishGuard._categorize_failures` запоминает такие тесты в `_flaky`,
  доступ через `FinishGuard.flaky`; `FinishGuard.verify_green` обнуляет список до каждой
  проверки, поэтому строка не переносится на следующий финиш.
- `agent/loop_finish.py`: `FLAKY_PASSED` — строка «Прошли со второго раза: <имена через запятую>»
  в ответе агенту и в итоговом тексте `Finisher.finish`; добавляется только при непустом списке
  нестабильных, иначе тексты прежние. Стоит отдельной строкой после блока красных тестов задания
  (в ответе перенос строки, в итоговом тексте пустая строка, как `BASE_RED_SUMMARY`), `parse_red_tests`
  его не разбирает.
