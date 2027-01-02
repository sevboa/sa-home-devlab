from __future__ import annotations

import logging
from collections.abc import Collection
from datetime import datetime

from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue import HubQueue

log = logging.getLogger(__name__)

LOST_AFTER_S = 180.0
LOST_JOB_TEXT = "исполнитель не ведёт это задание"


class LostJobs:
    def __init__(self, queue: HubQueue) -> None:
        self._queue = queue
        self._missing: dict[tuple[str, str], datetime] = {}

    async def note(
        self, executor: str, held: Collection[str], now: datetime | None = None
    ) -> list[str]:
        moment = now or utc_now()
        held_set = set(held)
        running = await self._queue.lookup.list_jobs(statuses=(protocol.STATUS_RUNNING,))
        missing_ids = [
            job.id for job in running if job.executor == executor and job.id not in held_set
        ]
        missing_set = set(missing_ids)
        for key in [key for key in self._missing if key[0] == executor and key[1] not in missing_set]:
            del self._missing[key]
        returned: list[str] = []
        for job_id in missing_ids:
            key = (executor, job_id)
            first_seen = self._missing.setdefault(key, moment)
            if (moment - first_seen).total_seconds() < LOST_AFTER_S:
                continue
            try:
                await self._queue.post_from_executor(
                    job_id,
                    protocol.MSG_REQUEUE,
                    {protocol.PAYLOAD_TEXT: LOST_JOB_TEXT},
                    executor=executor,
                )
            except HubError as exc:
                log.warning("Возврат потерянного задания %s отклонён: %s", job_id, exc)
                continue
            self._missing.pop(key, None)
            returned.append(job_id)
        return returned
