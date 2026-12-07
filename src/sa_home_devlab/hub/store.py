from __future__ import annotations

import hashlib
from dataclasses import dataclass

HEARTBEAT_FRESH_S = 120


@dataclass(frozen=True)
class Principal:
    name: str
    role: str


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()
