from __future__ import annotations

import asyncio
from typing import Any

from sa_home_devlab.agent.loop_state import AgentLimits
from sa_home_devlab.agent.model import ModelReply
from sa_home_devlab.config import DevlabProfileConfig
from sa_home_devlab.protocol import MSG_QUESTION, TOOL_ANSWER
from tests.unit.support import hub_env
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.test_devlab_agent_worker import make_worker, submit, submit_profile

env = hub_env.env

WRITE = tool_reply("write_file", "w1", path="out.txt", content="done\n")
FINISH = tool_reply("finish", "f1", summary="сделано")
REPLY_TOKENS = 110

READS = [
    tool_reply("read_file", "r1", path="out.txt"),
    tool_reply("read_file", "r2", path="RULES.md"),
    tool_reply("read_file", "r3", path="test.sh"),
]
WRITES = [
    tool_reply("write_file", "w1", path="out.txt", content=f"done{n}\n") for n in range(30)
]


class BlockingScripted(ScriptedChatModel):
    def __init__(self, block_at: set[int], *script: ModelReply) -> None:
        super().__init__(*script)
        self.block_at = block_at
        self.model_calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        extra: dict | None = None,
    ) -> ModelReply:
        self.model_calls += 1
        if self.model_calls in self.block_at:
            self.entered.set()
            await self.release.wait()
        return await super().complete(messages, tools)


async def live_during_call(model: BlockingScripted, worker, job_id: str) -> dict[str, Any]:
    model.entered = asyncio.Event()
    model.release = asyncio.Event()
    running = asyncio.create_task(worker.claim_once())
    async with asyncio.timeout(60):
        await model.entered.wait()
    try:
        return worker.live[job_id]
    finally:
        model.release.set()
        assert await running


async def test_second_step_reports_segment_steps_and_limits(env):
    job_id = await submit(env)
    limits = AgentLimits(max_steps=7, max_tokens=1000)
    model = BlockingScripted({2}, WRITE, WRITE, FINISH)
    worker = make_worker(env, model, limits=limits)
    live = await live_during_call(model, worker, job_id)

    assert live["segment_steps"] == 2
    assert live["max_steps"] == limits.max_steps
    assert live["max_tokens"] == limits.max_tokens
    assert await env.status(job_id) == "done"


async def test_profile_limits_change_reported_numbers(env):
    job_id = await submit_profile(env, "custom")
    limits = AgentLimits(max_steps=60, max_tokens=1000)
    profiles = {"custom": DevlabProfileConfig(max_steps=9, max_tokens=4000)}
    model = BlockingScripted({2}, WRITE, WRITE, FINISH)
    worker = make_worker(env, model, limits=limits, profiles=profiles)
    live = await live_during_call(model, worker, job_id)

    assert live["max_steps"] == 9
    assert live["max_tokens"] == 4000


async def test_no_token_limit_reports_zero(env):
    job_id = await submit(env)
    model = BlockingScripted({2}, WRITE, WRITE, FINISH)
    worker = make_worker(env, model, limits=AgentLimits(max_steps=60))
    live = await live_during_call(model, worker, job_id)

    assert live["max_tokens"] == 0


async def test_segment_steps_restart_after_steps_crane(env):
    job_id = await submit(env)
    limits = AgentLimits(max_steps=3)
    model = BlockingScripted({3, 4}, *READS, WRITE, FINISH)
    worker = make_worker(env, model, limits=limits)
    crane_live = await live_during_call(model, worker, job_id)
    assert crane_live["segment_steps"] == 3
    assert await env.status(job_id) == "waiting_owner"
    question = await env.store.queue.lookup.last_message(job_id, MSG_QUESTION)
    assert "лимит шагов 3" in question.payload["text"]

    await env.mcp.call(TOOL_ANSWER, id=job_id, text="продолжай")
    await worker.poll_once()
    resumed_live = await live_during_call(model, worker, job_id)

    assert resumed_live["segment_steps"] == 1
    assert resumed_live["model_steps"] == 3


async def test_token_limit_grows_after_crane_answer(env):
    job_id = await submit(env)
    limits = AgentLimits(max_tokens=REPLY_TOKENS * 6)
    model = BlockingScripted({6, 12}, *WRITES)
    worker = make_worker(env, model, limits=limits)
    first_live = await live_during_call(model, worker, job_id)
    assert first_live["segment_steps"] == 6
    assert first_live["max_tokens"] == REPLY_TOKENS * 6
    assert await env.status(job_id) == "waiting_owner"
    question = await env.store.queue.lookup.last_message(job_id, MSG_QUESTION)
    assert "потолок токенов" in question.payload["text"]

    await env.mcp.call(TOOL_ANSWER, id=job_id, text="продолжай")
    await worker.poll_once()
    resumed_live = await live_during_call(model, worker, job_id)

    assert resumed_live["max_tokens"] == REPLY_TOKENS * 12
    assert resumed_live["segment_steps"] == 6
