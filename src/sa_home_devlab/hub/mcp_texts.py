from __future__ import annotations

from functools import cache

from sa_home_devlab import protocol
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.mcp_limits import (
    BRANCHES_LIMIT_DEFAULT,
    BRANCHES_LIMIT_MAX,
    DIFF_CHARS_DEFAULT,
    DIFF_CHARS_MAX,
    FILE_LINES_DEFAULT,
    INBOX_DEFAULT_LIMIT,
    INBOX_KINDS,
    INBOX_MAX_LIMIT,
    LIST_DEFAULT_LIMIT,
    LIST_MAX_LIMIT,
)
from sa_home_devlab.hub.tool_texts import ToolTexts, load_catalog


async def model_warnings(ctx: Context, model: str) -> list[str]:
    names = {entry[protocol.MODEL_NAME] for entry in await ctx.store.models()}
    if model.strip() in names:
        return []
    return [error_text(ctx, "model_not_in_catalog", model=model.strip())]


TEXT_VALUES: dict[str, object] = {
    "test_wait_max": protocol.TEST_WAIT_MAX_S,
    "ask_wait_max": protocol.ASK_WAIT_MAX_S,
    "list_default": LIST_DEFAULT_LIMIT,
    "list_max": LIST_MAX_LIMIT,
    "inbox_default": INBOX_DEFAULT_LIMIT,
    "inbox_max": INBOX_MAX_LIMIT,
    "inbox_kinds": ", ".join(INBOX_KINDS),
    "branches_default": BRANCHES_LIMIT_DEFAULT,
    "branches_max": BRANCHES_LIMIT_MAX,
    "file_lines": FILE_LINES_DEFAULT,
    "diff_chars_default": DIFF_CHARS_DEFAULT,
    "diff_chars_max": DIFF_CHARS_MAX,
}


@cache
def tool_texts(lang: str) -> ToolTexts:
    return ToolTexts(load_catalog(lang), TEXT_VALUES)


def error_text(ctx: Context, key: str, **values: object) -> str:
    return tool_texts(ctx.tools_lang).error(key, **values)
