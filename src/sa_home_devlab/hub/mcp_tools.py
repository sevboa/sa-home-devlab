from __future__ import annotations

from pathlib import Path
from typing import Any

from sa_home_devlab import protocol, task_template
from sa_home_devlab.hub import mcp_epics, mcp_inbox, mcp_jobs, mcp_repos
from sa_home_devlab.hub.mcp_core import Context, Param, Tool
from sa_home_devlab.hub.task_parts import LEGACY_TASK_HINT
from sa_home_devlab.hub.tool_texts import ToolTexts

RESOURCES_DIR = Path(__file__).parent / "resources"
MARKDOWN_MIME = "text/markdown"


async def guide(ctx: Context) -> str:
    guide_file = f"{protocol.TOOL_GUIDE}.{ctx.tools_lang}.md"
    if ctx.content_dir is not None and (path := ctx.content_dir / guide_file).is_file():
        return path.read_text(encoding="utf-8")
    return task_template.architect_section()


ID = Param("id", "string", required=True)
TASK_PART_PARAMS = tuple(
    Param(name, "string", required=name in protocol.TASK_REQUIRED_PARTS) for name in protocol.TASK_PARTS
)
ADVICE_PARAMS = (Param(protocol.FIELD_ADVICE_ID, "string"), Param(protocol.FIELD_ADVICE_REPLY, "string"))
EPIC_TASK_ITEM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        **{name: {"type": "string"} for name in protocol.TASK_PARTS},
        "model": {"type": "string"},
        "profile": {"type": "string"},
        "paths": {"type": "array", "items": {"type": "string"}},
        "depends_on": {"type": "array", "items": {"type": "integer"}},
        "review": {"type": "boolean"},
    },
    "required": ["title", *protocol.TASK_REQUIRED_PARTS, "model", "paths"],
}

TOOLS: tuple[Tool, ...] = (
    Tool(
        protocol.TOOL_MODELS,
        (),
        mcp_jobs.models,
    ),
    Tool(
        protocol.TOOL_PROJECT_ADD,
        (Param("name", "string", required=True),),
        mcp_repos.project_add,
    ),
    Tool(protocol.TOOL_PROJECTS, (), mcp_repos.projects),
    Tool(
        protocol.TOOL_SUBMIT,
        (
            Param("project", "string", required=True),
            Param("model", "string", required=True),
            Param(protocol.FIELD_TITLE, "string"),
            *TASK_PART_PARAMS,
            Param("base_branch", "string"),
            Param("priority", "integer"),
            Param("profile", "string"),
            Param("purpose", "string"),
            Param("depends_on", "array"),
            Param("fallback", "string"),
            Param("compare_ref", "string"),
            *ADVICE_PARAMS,
        ),
        mcp_jobs.submit,
        retired={protocol.FIELD_TASK: LEGACY_TASK_HINT},
    ),
    Tool(
        protocol.TOOL_EPIC_SUBMIT,
        (
            Param("project", "string", required=True),
            Param("base_branch", "string", required=True),
            Param(
                "tasks",
                "array",
                required=True,
                items=EPIC_TASK_ITEM,
            ),
            Param("replaces", "string"),
            Param("notes", "string"),
            Param("priority", "integer"),
            *ADVICE_PARAMS,
        ),
        mcp_epics.epic_submit,
    ),
    Tool(
        protocol.TOOL_EPIC,
        (Param("id", "string", required=True),),
        mcp_epics.epic,
    ),
    Tool(
        protocol.TOOL_EPIC_RESUME,
        (Param("id", "string", required=True), Param("approve", "string")),
        mcp_epics.epic_resume,
    ),
    Tool(
        protocol.TOOL_EPIC_STOP,
        (Param("id", "string", required=True),),
        mcp_epics.epic_stop,
    ),
    Tool(
        protocol.TOOL_EPIC_DELETE,
        (Param("id", "string", required=True),),
        mcp_epics.epic_delete,
    ),
    Tool(
        protocol.TOOL_TEST,
        (
            Param("project", "string", required=True),
            Param("ref", "string"),
            Param("cmd", "string"),
            Param("args", "array"),
            Param("wait", "integer"),
            Param("depends_on", "array"),
            Param("fix_model", "string"),
        ),
        mcp_jobs.test,
    ),
    Tool(
        protocol.TOOL_TEST_LOG,
        (
            ID,
            Param("file", "string"),
        ),
        mcp_jobs.test_log,
    ),
    Tool(
        protocol.TOOL_ASK,
        (
            Param("project", "string"),
            Param("template", "string"),
            Param("fields", "object"),
            Param("model", "string"),
            Param("wait", "integer"),
            Param("id", "string"),
        ),
        mcp_jobs.ask,
    ),
    Tool(
        protocol.TOOL_LIST,
        (
            Param("statuses", "array"),
            Param("client", "string"),
            Param("limit", "integer"),
            Param("offset", "integer"),
        ),
        mcp_jobs.list_jobs,
    ),
    Tool(
        protocol.TOOL_STATUS,
        (ID, Param(protocol.FIELD_PEEK, "boolean")),
        mcp_jobs.status,
    ),
    Tool(
        protocol.TOOL_INBOX,
        (
            Param("job_id", "string"),
            Param("unread", "boolean"),
            Param("since", "integer"),
            Param("after", "string"),
            Param("before", "string"),
            Param("kinds", "array", items={"type": "string"}),
            Param("limit", "integer"),
        ),
        mcp_inbox.inbox,
    ),
    Tool(
        protocol.TOOL_ACK,
        (Param("upto", "integer", required=True),),
        mcp_inbox.ack,
    ),
    Tool(
        protocol.TOOL_ANSWER,
        (ID, Param("text", "string", required=True)),
        mcp_inbox.answer,
    ),
    Tool(
        protocol.TOOL_RESUME,
        (
            ID,
            Param("text", "string"),
            Param("model", "string"),
            Param("unlock", "array", items={"type": "string"}),
        ),
        mcp_jobs.resume,
    ),
    Tool(
        protocol.TOOL_STOP,
        (ID,),
        mcp_jobs.stop,
    ),
    Tool(
        protocol.TOOL_RELEASE,
        (ID,),
        mcp_jobs.release,
    ),
    Tool(
        protocol.TOOL_REVIEW,
        (
            ID,
            Param("verdict", "string", required=True),
            Param(
                "issues",
                "array",
                items={
                    "type": "object",
                    "properties": {
                        protocol.FIELD_TAG: {"type": "string"},
                        protocol.FIELD_NOTE: {"type": "string"},
                    },
                    "required": [protocol.FIELD_TAG, protocol.FIELD_NOTE],
                },
            ),
            Param("fix_commit", "string"),
            Param("tests", "string"),
        ),
        mcp_jobs.review,
    ),
    Tool(
        protocol.TOOL_REVIEWS,
        (
            Param("model", "string"),
            Param("since", "string"),
        ),
        mcp_jobs.reviews,
    ),
    Tool(
        protocol.TOOL_BRANCHES,
        (
            Param("project", "string", required=True),
            Param("prefix", "string"),
            Param("limit", "integer"),
        ),
        mcp_repos.branches,
    ),
    Tool(
        protocol.TOOL_BASE,
        (
            Param("project", "string", required=True),
            Param("name", "string", required=True),
            Param("from_ref", "string", required=True),
        ),
        mcp_repos.base,
    ),
    Tool(
        protocol.TOOL_FILE,
        (
            Param("project", "string", required=True),
            Param("ref", "string", required=True),
            Param("path", "string", required=True),
            Param("start_line", "integer"),
            Param("max_lines", "integer"),
        ),
        mcp_repos.read_file,
    ),
    Tool(
        protocol.TOOL_DIFF,
        (
            Param("project", "string", required=True),
            Param("ref", "string", required=True),
            Param("base", "string", required=True),
            Param("paths", "array"),
            Param("max_chars", "integer"),
        ),
        mcp_repos.show_diff,
    ),
    Tool(
        protocol.TOOL_WATCH,
        (
            Param("chat_id", "string", required=True),
            Param("ids", "array", required=True),
        ),
        mcp_inbox.watch,
    ),
    Tool(
        protocol.TOOL_UNWATCH,
        (
            Param("chat_id", "string", required=True),
            Param("ids", "array", required=True),
        ),
        mcp_inbox.unwatch,
    ),
)

GUIDE_TOOL = Tool(
    protocol.TOOL_GUIDE,
    (),
    guide,
)

TOOLS_BY_NAME = {tool.name: tool for tool in (*TOOLS, GUIDE_TOOL)}


def visible_tools(granted: tuple[str, ...] = ()) -> tuple[Tool, ...]:
    if not granted:
        return TOOLS
    return tuple(tool for tool in TOOLS_BY_NAME.values() if tool.name in set(granted))


RESOURCE_URIS: tuple[str, ...] = (protocol.RESOURCE_TASK_TEMPLATE, protocol.RESOURCE_USAGE)


def read_resource(uri: str, texts: ToolTexts) -> str:
    return (RESOURCES_DIR / texts.resource(uri)["file"]).read_text(encoding="utf-8")
