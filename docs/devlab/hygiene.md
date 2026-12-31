# Гигиена кода и ворота качества

Встроенный пакет `src/sa_home_devlab/hygiene/` проверяет правила комментариев, докстрингов, аннотаций `# WHY:` / `# INVARIANT:` и запрещённых паттернов (включая утечку приватных адресов). Проверка запускается как локально через CLI, так и автоматически на стороне исполнителя внутри `FinishGuard._hygiene_failure`.

## Правила и коды нарушений (`hygiene/checker.py`)

| Код | Применимость | Условие нарушения |
|---|---|---|
| `syntax` | `.py` | `SyntaxError` при `ast.parse` или `tokenize.TokenError` при разборе токенов (возвращается как нарушение без падения проверяльщика) |
| `encoding` | `.py` (`check_bytes`) | Файл не декодируется в строгом UTF-8 |
| `docstring` | `.py` | Наличие докстринга у модуля, класса, функции или `async def` (`ast.get_docstring`) |
| `comment` | `.py` | Любой комментарий `#`, не являющийся инструментальной прагмой (`# noqa`, `# type:`, `# pragma`, `# fmt:`, `# ruff:`) и не начинающийся с `# WHY:` или `# INVARIANT:` |
| `empty_why` | `.py` | Аннотация `# WHY:` или `# INVARIANT:` без поясняющего текста |
| `why_too_long` | `.py` | Длина строки `# WHY:` / `# INVARIANT:` превышает `max_why_len` (по умолчанию `DEFAULT_MAX_WHY_LEN = 100`) |
| `too_many_why` | `.py` | Суммарное количество `# WHY:` и `# INVARIANT:` в файле превышает `max_why` (по умолчанию `DEFAULT_MAX_WHY = 5`) |
| `forbidden` | Текстовые файлы (`DEFAULT_TEXT_EXTS`: `.py`, `.md`, `.json`, `.ndjson`, `.toml`, `.txt`; или только `.py` при `--py-only`) | Совпадение строки с любым подключённым регулярным выражением запрета (регистронезависимо) |

По умолчанию при обходе пропускаются каталоги `HIDDEN_DIRS` (`.git`, `__pycache__`, `.venv`, `.pytest_cache`, `.ruff_cache`, `.mypy_cache`) и любые сегменты пути из `exclude_parts`.

### Публичный режим (`--public`) и запрещённые паттерны (`load_forbid_patterns`)

При включении `public = true` (`--public`) автоматически подключаются:

1. **`CGNAT_RE`** — регулярное выражение для обнаружения IPv4-адресов диапазона RFC 6598 CGNAT (`100.64.0.0/10`), с исключением документационных примеров вида `100.64.0.0`–`100.64.0.9`.
2. **`SA_HOME_HYGIENE_FORBID_REGEX`** (`ENV_FORBID_REGEX`) — дополнительное регулярное выражение из переменной окружения (используется для проверки приватных идентификаторов без сохранения их в публичном репозитории).

Дополнительно можно передавать явные `--forbid-regex` и файлы со списком выражений `--forbid-file` (по одному на строку, пустые строки и `#`-комментарии пропускаются).

## Интерфейс командной строки (`hygiene/cli.py`)

```bash
python -m sa_home_devlab.hygiene [пути...] [флаги]
```

Если пути не переданы, проверяются существующие каталоги из `DEFAULT_ROOTS = ("src", "tests", "docs")`. Код возврата: `0` — нарушений нет, `1` — найдены нарушения.

| Флаг | По умолчанию | Назначение |
|---|---|---|
| `--public` | `false` | Включить `CGNAT_RE` и переменную окружения `SA_HOME_HYGIENE_FORBID_REGEX` |
| `--forbid-regex <re>` | `[]` | Дополнительное регулярное выражение запрета (можно повторять) |
| `--forbid-file <path>` | `[]` | Файл со списком регулярных выражений (можно повторять) |
| `--forbid-hint <text>` | `""` | Подсказка, дописываемая к сообщению о нарушении `forbidden` |
| `--max-why <int>` | `5` | Максимум `# WHY:` + `# INVARIANT:` на один `.py`-файл |
| `--max-why-len <int>` | `100` | Максимальная длина строки аннотации |
| `--exclude-part <name>` | `[]` | Исключить сегмент пути из проверки (можно повторять) |
| `--py-only` | `false` | Применять `forbidden`-проверки только к `.py`-файлам |
| `--stats-json` | `false` | Вывести нарушения в `stderr`, а JSON-статистику `HygieneReport.to_stats_dict()` в `stdout` |

> **Замечание о запуске без установленных зависимостей пакета:** сами модули `hygiene/checker.py` и `hygiene/cli.py` используют **только стандартную библиотеку Python**, но вызов `python -m sa_home_devlab.hygiene` предварительно импортирует `sa_home_devlab/__init__.py` (который подтягивает `sa_home_node`, `aiohttp`, `aiosqlite`, `pydantic`). В чистом Python без окружения пакета запускайте проверяльщик из установленного venv либо обращайтесь к модулям `hygiene/` напрямую по пути файла.

## Интеграция с `FinishGuard` и сравнение с базой (`diff_findings`)

В спецификации проекта (`<specs_dir>/<project>.toml` или `.devlab.toml`) проверка включается секцией `[hygiene]` (`executor/spec.py:HygieneSection` → `agent/spec.py:HygieneSpec`):

```toml
[hygiene]
enabled = true
public = true
forbid_regex = ""
forbid_hint = "убери приватный идентификатор"
max_why = 5
max_why_len = 100
exclude_parts = ["fixtures"]
py_only = false
```

- Регулярное выражение `forbid_regex` валидируется при загрузке спецификации и выполняется **на хосте исполнителя** (`FinishGuard._hygiene_failure`), поэтому приватные паттерны никогда не попадают внутрь контейнера песочницы и не раскрываются в тексте отказа.
- Для каждого изменённого файла, существовавшего на базе, вызывается `diff_findings(cur_findings, base_findings, current_stats=..., base_stats=...)`:
  - нарушения сопоставляются как мультимножество по ключу `(path, code, message)` **без номера строки** (сдвиг строк не создаёт ложных срабатываний);
  - для кода `too_many_why` уже имевшееся на базе нарушение пропускается, если суммарное число `# WHY:` + `# INVARIANT:` не выросло относительно базы.

## Ворота качества репозитория `sa-home-devlab`

| Проверка | Команда | Конфигурация и поведение |
|---|---|---|
| Тесты | `pytest -q` | `pyproject.toml`: `asyncio_mode = "auto"`, `testpaths = ["tests"]`, поддерживаются `pytest-xdist` и `pytest-timeout` |
| Линтер | `ruff check src tests` | `line-length = 110`, `target-version = "py311"`, наборы правил `E4, E7, E9, F, B, I, UP, ASYNC` (кроме `ASYNC109`; в `tests/*` также `ASYNC110`) |
| Типизация | `python tools/check_types.py --base <ref>` | Собирает список изменённых и новых `src/**/*.py` относительно `<ref>` (или принимает файлы аргументами) и запускает `ty check --project . --extra-search-path src` |
| Границы импорта | `python tools/check_imports.py` | Проверяет по AST матрицу изоляции 5 внутренних пакетов (`hub`, `executor`, `agent`, `models`, `bot`), `protocol.py` и `wire.py` с учётом `tools/legacy_imports.toml` (флаг `--stale error` по умолчанию падает при устаревших записях) |
| Гигиена | `python -m sa_home_devlab.hygiene --public` | Проверяет `src`, `tests`, `docs` на правила комментариев, докстрингов и публичную чистоту |
