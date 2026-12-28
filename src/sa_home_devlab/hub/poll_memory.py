from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from collections.abc import Collection
from typing import Any

from sa_home_devlab import protocol

REMEMBERED_REPLIES_MAX = 1024
UNCHANGED_NOTE = (
    "Nothing changed since your previous call with the same arguments. Do not poll again in this reply: "
    "wait for an event (devlab-monitor / nodectl devlab watch), or finish the reply and tell the owner what you are waiting for."
)
RUNNING_NOTE = (
    "Status unchanged, the job is {activity} (last step {idle_s} s ago). "
    "Do not poll again in this reply: wait for an event (devlab-monitor / nodectl devlab watch)."
)


def running_note(activity: str, idle_s: int) -> str:
    return RUNNING_NOTE.format(activity=activity, idle_s=idle_s)


class PollMemory:
    def __init__(self, capacity: int = REMEMBERED_REPLIES_MAX) -> None:
        self._capacity = capacity
        self._fingerprints: OrderedDict[str, str] = OrderedDict()

    def mark(
        self,
        client: str,
        tool: str,
        arguments: dict[str, Any],
        reply: dict[str, Any],
        volatile_fields: Collection[str] = (),
        note: str = UNCHANGED_NOTE,
    ) -> dict[str, Any]:
        key = json.dumps([client, tool, arguments], sort_keys=True, default=str)
        stable = {name: value for name, value in reply.items() if name not in volatile_fields}
        fingerprint = hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()
        previous = self._fingerprints.pop(key, None)
        self._fingerprints[key] = fingerprint
        if len(self._fingerprints) > self._capacity:
            self._fingerprints.popitem(last=False)
        if previous != fingerprint:
            return reply
        return reply | {protocol.FIELD_UNCHANGED: True, protocol.FIELD_NOTE: note}
