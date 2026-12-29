from __future__ import annotations

import json
import re
import secrets
from collections.abc import Collection
from typing import Any

import aiosqlite
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_rows import load_job, post_message
from sa_home_devlab.wire import Job

BRANCH_TAIL_RE = re.compile(r"^[A-Za-z0-9._/-]+$")
JOB_ID_ALPHABET = "23456789abcdefghjkmnpqrstuvwxyz"
JOB_ID_LENGTH = 6
JOB_ID_ATTEMPTS = 20


def valid_base_branch(name: str) -> bool:
    if name.startswith(protocol.BASE_BRANCH_PREFIX):
        tail = name[len(protocol.BASE_BRANCH_PREFIX) :]
    elif name.startswith(protocol.AGENT_BRANCH_PREFIX):
        tail = name[len(protocol.AGENT_BRANCH_PREFIX) :]
    elif name.startswith(protocol.EPIC_BRANCH_PREFIX):
        tail = name[len(protocol.EPIC_BRANCH_PREFIX) :]
    else:
        return False
    return bool(tail) and BRANCH_TAIL_RE.match(tail) is not None and ".." not in name


def fix_task_text(ref: str, payload: dict[str, Any]) -> str:
    lines = [f"# fix: красный прогон {ref}", ""]
    for failure in payload.get(protocol.PAYLOAD_FAILURES, []):
        lines.append(f"- {failure[protocol.FAILURE_NAME]}")
        lines.append(f"  {failure[protocol.FAILURE_EXCERPT]}")
    lines += [
        "```",
        payload.get(protocol.PAYLOAD_TAIL, "")[-protocol.FIX_TAIL_CHARS :],
        "```",
        "",
        "Почини упавшие тесты минимальной правкой, не меняя смысла тестов; прогони их и `checks`.",
    ]
    return "\n".join(lines)


async def check_deps(conn: aiosqlite.Connection, client: str, deps: list[str]) -> None:
    for dep in deps:
        cur = await conn.execute(
            "SELECT 1 FROM jobs WHERE id = ? AND client = ?", (dep, client)
        )
        if not await cur.fetchone():
            raise HubError("dependency_missing", dependency=dep)


async def insert_agent_job(
    conn: aiosqlite.Connection,
    client: str,
    project: str,
    model: str,
    task: str,
    base_branch: str | None,
    priority: int,
    profile: str,
    purpose: str,
    depends_on: Collection[str] = (),
    fallback: str = "",
    executor: str | None = None,
    extra_params: dict[str, Any] | None = None,
) -> Job:
    job_id = await free_id(conn)
    params_dict = {protocol.PARAM_PROFILE: profile, protocol.PARAM_PURPOSE: purpose}
    deps = list(dict.fromkeys(depends_on))
    if deps:
        params_dict[protocol.PARAM_DEPENDS_ON] = deps
    if fallback:
        params_dict[protocol.PARAM_FALLBACK] = fallback
    if extra_params:
        params_dict.update(extra_params)
    await conn.execute(
        "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, priority,"
        " status, created, executor, params) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            job_id,
            protocol.JOB_KIND_AGENT,
            project,
            client,
            model,
            task,
            base_branch or protocol.BASE_BRANCH_PREFIX + job_id,
            priority,
            protocol.STATUS_QUEUED,
            utc_now().isoformat(),
            executor,
            json.dumps(params_dict, ensure_ascii=False),
        ),
    )
    return await load_job(conn, job_id)


async def maybe_fix_job(
    conn: aiosqlite.Connection, job: Job, payload: dict[str, Any]
) -> None:
    fix_model = job.params.get(protocol.PARAM_FIX_MODEL, "")
    round_no = job.params.get(protocol.PARAM_FIX_ROUND, 0)
    if payload.get(protocol.PAYLOAD_EXIT_CODE) != 0 and fix_model:
        ref = job.params[protocol.FIELD_REF]
        if round_no >= protocol.FIX_MAX_ROUNDS:
            await post_message(
                conn,
                job.id,
                protocol.DIRECTION_TO_CLIENT,
                protocol.MSG_FIX_EXHAUSTED,
                {
                    protocol.PAYLOAD_TEXT: (
                        f"fix не справился за {protocol.FIX_MAX_ROUNDS} круга, "
                        f"нужен владелец: {ref}"
                    )
                },
            )
        else:
            await insert_agent_job(
                conn,
                job.client,
                job.project,
                fix_model,
                fix_task_text(ref, payload),
                ref,
                0,
                protocol.FIX_PROFILE,
                protocol.PURPOSE_FIX,
                extra_params={
                    protocol.PARAM_FIX_OF: job.id,
                    protocol.PARAM_FIX_ROUND: round_no + 1,
                    protocol.PARAM_FIX_MODEL: fix_model,
                },
            )


async def maybe_retest(conn: aiosqlite.Connection, job: Job) -> None:
    if (
        job.kind == protocol.JOB_KIND_AGENT
        and job.params.get(protocol.PARAM_PURPOSE) == protocol.PURPOSE_FIX
        and job.params.get(protocol.PARAM_FIX_MODEL, "")
    ):
        await insert_full_test_job(
            conn,
            job.client,
            job.project,
            protocol.AGENT_BRANCH_PREFIX + job.id,
            {
                protocol.PARAM_FIX_MODEL: job.params[protocol.PARAM_FIX_MODEL],
                protocol.PARAM_FIX_ROUND: job.params[protocol.PARAM_FIX_ROUND],
            },
        )


async def insert_full_test_job(
    conn: aiosqlite.Connection,
    client: str,
    project: str,
    ref: str,
    extra_params: dict[str, Any],
) -> Job:
    return await insert_job(
        conn,
        kind=protocol.JOB_KIND_TEST,
        client=client,
        project=project,
        model="",
        task="",
        params={
            protocol.FIELD_REF: ref,
            protocol.FIELD_CMD: "",
            protocol.FIELD_ARGS: [],
            **extra_params,
        },
    )


async def insert_job(
    conn: aiosqlite.Connection,
    kind: str,
    client: str,
    project: str,
    model: str,
    task: str,
    params: dict[str, Any],
) -> Job:
    job_id = await free_id(conn)
    await conn.execute(
        "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, priority,"
        " status, created, params) VALUES (?, ?, ?, ?, ?, ?, '', 0, ?, ?, ?)",
        (
            job_id,
            kind,
            project,
            client,
            model,
            task,
            protocol.STATUS_QUEUED,
            utc_now().isoformat(),
            json.dumps(params, ensure_ascii=False),
        ),
    )
    return await load_job(conn, job_id)


async def free_id(conn: aiosqlite.Connection) -> str:
    for _ in range(JOB_ID_ATTEMPTS):
        job_id = "".join(secrets.choice(JOB_ID_ALPHABET) for _ in range(JOB_ID_LENGTH))
        cur = await conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,))
        if not await cur.fetchone():
            return job_id
    raise HubError("job_id_exhausted")
