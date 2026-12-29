from __future__ import annotations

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
EXECUTE_DEFINITION = _schema(
    TOOL_EXECUTE,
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
    "функцию — source() и replace_source(), без чтения всего файла. Функции:\n" + api_stubs(""),
    code=_text("Код Python"),
)

SEARCH_DEFINITION_EN = _schema(TOOL_SEARCH, SEARCH_DESCRIPTION_EN, query=_text(SEARCH_QUERY_EN))
EXECUTE_DEFINITION_CB_V5 = _schema(
    TOOL_EXECUTE,
    EXECUTE_DESCRIPTION_CB_V5_EN + api_stubs("", SCRIPT_API_CB_V5_EN),
    code=_text(EXECUTE_CODE_EN),
)
EXECUTE_DEFINITION_CB_V5_RED = _schema(
    TOOL_EXECUTE,
    EXECUTE_DESCRIPTION_CB_V5_EN + api_stubs("", SCRIPT_API_CB_V5_RED_EN),
    code=_text(EXECUTE_CODE_EN),
)
EXECUTE_DEFINITION_EN = _schema(
    TOOL_EXECUTE,
    EXECUTE_DESCRIPTION_EN + api_stubs("", SCRIPT_API_EN),
    code=_text(EXECUTE_CODE_EN),
)


_EXECUTE_HEAD_RU = EXECUTE_DEFINITION["function"]["description"].removesuffix(api_stubs(""))
EXECUTE_DEFINITION_R2 = _schema(
    TOOL_EXECUTE,
    _EXECUTE_HEAD_RU.replace(
        f"до {SCRIPT_OUTPUT_CHARS} симв.", f"до {SCRIPT_OUTPUT_MAX_CHARS_R2} симв."
    )
    + api_stubs("", SCRIPT_API_R2),
    code=_text("Код Python"),
)
EXECUTE_DEFINITION_R2_EN = _schema(
    TOOL_EXECUTE,
    EXECUTE_DESCRIPTION_EN.replace(
        f"up to {SCRIPT_OUTPUT_CHARS} chars", f"up to {SCRIPT_OUTPUT_MAX_CHARS_R2} chars"
    )
    + api_stubs("", SCRIPT_API_R2_EN),
    code=_text(EXECUTE_CODE_EN),
)


def without_ask_owner(api: tuple[tuple[str, str, str], ...]) -> tuple[tuple[str, str, str], ...]:
    return tuple(entry for entry in api if entry[0] != TOOL_ASK_OWNER)


def _strip_ask_owner_head(text: str) -> str:
    return text.replace(
        "finish() and ask_owner() end the script", "finish() ends the script"
    ).replace(
        "finish() и ask_owner() завершают скрипт", "finish() завершает скрипт"
    )


def _execute_without_ask_owner(
    definition: dict[str, Any], api: tuple[tuple[str, str, str], ...]
) -> dict[str, Any]:
    description = definition["function"]["description"]
    head = _strip_ask_owner_head(description.removesuffix(api_stubs("", api)))
    code_desc = definition["function"]["parameters"]["properties"]["code"]["description"]
    return _schema(
        TOOL_EXECUTE,
        head + api_stubs("", without_ask_owner(api)),
        code=_text(code_desc),
    )


TOOL_DEFINITIONS_NO_ASK = [d for d in TOOL_DEFINITIONS if d["function"]["name"] != TOOL_ASK_OWNER]
EXECUTE_DEFINITION_NO_ASK = _execute_without_ask_owner(EXECUTE_DEFINITION, SCRIPT_API)
EXECUTE_DEFINITION_EN_NO_ASK = _execute_without_ask_owner(EXECUTE_DEFINITION_EN, SCRIPT_API_EN)
EXECUTE_DEFINITION_R2_NO_ASK = _execute_without_ask_owner(EXECUTE_DEFINITION_R2, SCRIPT_API_R2)
EXECUTE_DEFINITION_R2_EN_NO_ASK = _execute_without_ask_owner(
    EXECUTE_DEFINITION_R2_EN, SCRIPT_API_R2_EN
)
EXECUTE_DEFINITION_CB_V5_NO_ASK = _execute_without_ask_owner(
    EXECUTE_DEFINITION_CB_V5, SCRIPT_API_CB_V5_EN
)
