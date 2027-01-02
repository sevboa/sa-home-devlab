from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from sa_home_devlab import protocol
from sa_home_devlab.agent.model import ModelFactory
from sa_home_devlab.hub.mcp_jobs import filled_prompt
from sa_home_devlab.wire import Job

ASK_FIELDS_PARAM = "fields"
ASK_USER_ROLE = "user"


class AskAnswerer(Protocol):
    async def complete(self, job: Job, fields: Mapping[str, str]) -> str: ...


class AskRunner:
    def __init__(self, models: ModelFactory) -> None:
        self._models = models

    async def complete(self, job: Job, fields: Mapping[str, str]) -> str:
        prompt = filled_prompt(job.task, dict(fields)) if fields else job.task
        messages = [{"role": ASK_USER_ROLE, "content": prompt}]
        request_params = job.params.get(protocol.PARAM_REQUEST)
        reply = await self._models(job.model, job.id).complete(messages, [], extra=request_params)
        return reply.content
