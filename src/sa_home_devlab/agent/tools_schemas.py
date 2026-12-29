from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from typing import Any

from sa_home_devlab.agent.prompt_en import (
    EXECUTE_CODE_EN,
    EXECUTE_DESCRIPTION_CB_V5_EN,
    EXECUTE_DESCRIPTION_EN,
    SCRIPT_API_CB_V5_EN,
    SCRIPT_API_CB_V5_RED_EN,
    SCRIPT_API_EN,
    SCRIPT_API_R2_EN,
    SEARCH_DESCRIPTION_EN,
    SEARCH_QUERY_EN,
)
from sa_home_devlab.agent.remote import SCRIPT_OUTPUT_MAX_CHARS_R2
from sa_home_devlab.agent.script import SCRIPT_API, SCRIPT_API_R2, SCRIPT_OUTPUT_CHARS, api_stubs
from sa_home_devlab.agent.tools_base import (
    TOOL_ASK_OWNER,
    TOOL_EDIT_FILE,
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_GREP,
    TOOL_LIST_FILES,
    TOOL_ORDER_TEST,
    TOOL_READ_FILE,
    TOOL_RUN_COMMAND,
    TOOL_RUN_TESTS,
    TOOL_SEARCH,
    TOOL_STEP_DONE,
    TOOL_WRITE_FILE,
)


def _schema(name: str, description: str, **properties: dict[str, str]) -> dict[str, Any]:
    required = [key for key, spec in properties.items() if not spec.pop("optional", None)]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _text(description: str, optional: bool = False) -> dict[str, Any]:
    return {
        "type": "string",
        "description": description,
        **({"optional": True} if optional else {}),
    }


def _integer(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description, "optional": True}


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _schema(
        TOOL_LIST_FILES,
        "Список файлов проекта (относительные пути).",
        prefix=_text("Только пути, начинающиеся с этого префикса", optional=True),
    ),
    _schema(
        TOOL_READ_FILE,
        "Читает файл по строкам; за вызов отдаёт сколько поместится, в ответе видно, сколько "
        "строк всего.",
        path=_text("Путь файла"),
        start_line=_integer("Первая строка, с 1"),
        end_line=_integer("Последняя строка включительно"),
    ),
    _schema(
        TOOL_GREP,
        "Поиск регулярного выражения по текстовым файлам проекта.",
        pattern=_text("Регулярное выражение"),
        path_prefix=_text("Искать только в путях с этим префиксом", optional=True),
    ),
    _schema(
        TOOL_EDIT_FILE,
        "Заменяет в файле один фрагмент old на new. Фрагмент должен встречаться ровно один раз.",
        path=_text("Путь файла"),
        old=_text("Заменяемый фрагмент"),
        new=_text("Новый фрагмент"),
    ),
    _schema(
        TOOL_WRITE_FILE,
        "Создаёт файл или полностью перезаписывает его.",
        path=_text("Путь файла"),
        content=_text("Содержимое файла"),
    ),
    _schema(
        TOOL_RUN_COMMAND,
        "Запускает разрешённую команду без оболочки.",
        command=_text("Команда одной строкой"),
    ),
    _schema(
        TOOL_RUN_TESTS,
        "Запускает указанные тесты проекта (узкий прогон). paths обязателен: весь набор "
        "проверит finish.",
        paths=_text("Пути тестов через пробел; paths обязателен"),
    ),
    _schema(
        TOOL_STEP_DONE,
        "Фиксирует законченный шаг. Принимается только при зелёных тестах и стражах проекта.",
        title=_text("Что сделано на этом шаге, одной строкой"),
    ),
    _schema(
        TOOL_ASK_OWNER,
        "Задаёт вопрос владельцу и ждёт ответа (может занять часы). Только если без ответа "
        "нельзя двигаться дальше.",
        question=_text("Вопрос с нужным контекстом"),
    ),
    _schema(
        TOOL_FINISH,
        "Завершает работу. Принимается только при изменённых файлах и зелёных тестах.",
        summary=_text("Что сделано"),
    ),
    _schema(
        TOOL_ORDER_TEST,
        "Заказать прогон файла path с замечанием reason: заказ закрывает задание, хаб "
        "перезапустит задание, которое проверяет этот файл, с этим замечанием.",
        path=_text("Путь тест-файла, который нужно перезапустить"),
        reason=_text("Замечание для задания, которое проверяет этот файл"),
    ),
]

SEARCH_DEFINITION = _schema(
    TOOL_SEARCH,
    "Сигнатуры функций API, которые есть внутри кода execute: те, у которых query в имени или "
    "описании; пустой query — все функции.",
    query=_text("Слово из имени или описания функции; пустая строка — все функции"),
)
EXECUTE_CODE = "Код Python"
EXECUTE_DESCRIPTION = (
    "Исполняет код Python в корне проекта (src в sys.path, пакеты проекта импортируются). "
    "Функции ниже уже определены, import для них не нужен; это функции Python, а не "
    "инструменты, вызывай их только внутри кода. Код исполняется сразу, по порядку, "
    "как обычный Python. Виден вывод print() и значение последнего выражения, как в Jupyter; "
    f"до {SCRIPT_OUTPUT_CHARS} симв. (начало). Процесс один на задание: переменные, импорты и "
    "функции сохраняются между вызовами, как в Jupyter; прочитанное держи в переменной и не "
    "перечитывай. После таймаута или падения процесса состояние сбрасывается. Новый вызов — "
    "только когда нужно суждение о ещё не виденном тексте; остальное решай условием в этом. "
    "finish() закрывает все шаги задания; finish() и ask_owner() завершают скрипт; "
    "step_done() необязателен и не завершает: принят — скрипт "
    "идёт дальше, отклонён — StepRejected с причиной и остановка. Вопросы о коде (где "
    "определено имя, кто его вызывает, кто импортирует модуль) — к definition(), callers(), "
    "importers(): они разбирают импорты и точны; grep() — для текста. Увидеть или изменить одну "
    "функцию — source() и replace_source(), без чтения всего файла. Функции:\n"
)
SEARCH_DEFINITION_EN = _schema(TOOL_SEARCH, SEARCH_DESCRIPTION_EN, query=_text(SEARCH_QUERY_EN))
ScriptApi = tuple[tuple[str, str, str], ...]


def visible_api(api: ScriptApi, hidden: frozenset[str]) -> ScriptApi:
    return tuple(entry for entry in api if entry[0] not in hidden)


def hidden_functions(*, allow_ask_owner: bool, allow_order_test: bool) -> frozenset[str]:
    allowed = {TOOL_ASK_OWNER: allow_ask_owner, TOOL_ORDER_TEST: allow_order_test}
    return frozenset(name for name, is_allowed in allowed.items() if not is_allowed)


def _without_ask_owner(text: str) -> str:
    return text.replace(
        "finish() and ask_owner() end the script", "finish() ends the script"
    ).replace(
        "finish() и ask_owner() завершают скрипт", "finish() завершает скрипт"
    )


@dataclass(frozen=True)
class ExecuteText:
    head: str
    api: ScriptApi
    code: str


@cache
def execute_definition(text: ExecuteText, hidden: frozenset[str]) -> dict[str, Any]:
    head = _without_ask_owner(text.head) if TOOL_ASK_OWNER in hidden else text.head
    return _schema(
        TOOL_EXECUTE,
        head + api_stubs("", visible_api(text.api, hidden)),
        code=_text(text.code),
    )


EXECUTE_TEXT = ExecuteText(EXECUTE_DESCRIPTION, SCRIPT_API, EXECUTE_CODE)
EXECUTE_TEXT_EN = ExecuteText(EXECUTE_DESCRIPTION_EN, SCRIPT_API_EN, EXECUTE_CODE_EN)
EXECUTE_TEXT_CB_V5 = ExecuteText(
    EXECUTE_DESCRIPTION_CB_V5_EN, SCRIPT_API_CB_V5_EN, EXECUTE_CODE_EN
)
EXECUTE_TEXT_CB_V5_RED = ExecuteText(
    EXECUTE_DESCRIPTION_CB_V5_EN, SCRIPT_API_CB_V5_RED_EN, EXECUTE_CODE_EN
)
EXECUTE_TEXT_R2 = ExecuteText(
    EXECUTE_DESCRIPTION.replace(
        f"до {SCRIPT_OUTPUT_CHARS} симв.", f"до {SCRIPT_OUTPUT_MAX_CHARS_R2} симв."
    ),
    SCRIPT_API_R2,
    EXECUTE_CODE,
)
EXECUTE_TEXT_R2_EN = ExecuteText(
    EXECUTE_DESCRIPTION_EN.replace(
        f"up to {SCRIPT_OUTPUT_CHARS} chars", f"up to {SCRIPT_OUTPUT_MAX_CHARS_R2} chars"
    ),
    SCRIPT_API_R2_EN,
    EXECUTE_CODE_EN,
)
DEFAULT_HIDDEN = hidden_functions(allow_ask_owner=True, allow_order_test=False)
EXECUTE_DEFINITION = execute_definition(EXECUTE_TEXT, DEFAULT_HIDDEN)
EXECUTE_DEFINITION_EN = execute_definition(EXECUTE_TEXT_EN, DEFAULT_HIDDEN)
EXECUTE_DEFINITION_CB_V5 = execute_definition(EXECUTE_TEXT_CB_V5, DEFAULT_HIDDEN)
EXECUTE_DEFINITION_R2 = execute_definition(EXECUTE_TEXT_R2, DEFAULT_HIDDEN)
EXECUTE_DEFINITION_R2_EN = execute_definition(EXECUTE_TEXT_R2_EN, DEFAULT_HIDDEN)
