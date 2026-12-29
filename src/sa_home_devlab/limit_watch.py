from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sa_home_devlab import protocol

NEAR_PERCENT_NUMERATOR = 7
NEAR_PERCENT_DENOMINATOR = 10

RESOURCE_FIELDS: dict[str, tuple[str, str, str, str]] = {
    protocol.LIMIT_RESOURCE_STEPS: (
        protocol.FIELD_SEGMENT_STEPS,
        protocol.FIELD_MAX_STEPS,
        "шаги",
        "steps",
    ),
    protocol.LIMIT_RESOURCE_TOKENS: (
        protocol.FIELD_SEGMENT_TOKENS,
        protocol.FIELD_MAX_TOKENS,
        "токены",
        "tokens",
    ),
}


def used_and_max(entry: Mapping[str, Any], resource: str) -> tuple[int, int] | None:
    used_field, max_field, _, _ = RESOURCE_FIELDS[resource]
    used = entry.get(used_field)
    maximum = entry.get(max_field)
    if not isinstance(used, int) or isinstance(used, bool) or used <= 0:
        return None
    if not isinstance(maximum, int) or isinstance(maximum, bool) or maximum <= 0:
        return None
    return used, maximum


def threshold(maximum: int) -> int:
    return maximum * NEAR_PERCENT_NUMERATOR


def near(entry: Mapping[str, Any]) -> list[str]:
    resources = []
    for resource in RESOURCE_FIELDS:
        pair = used_and_max(entry, resource)
        if pair is not None and pair[0] * NEAR_PERCENT_DENOMINATOR >= threshold(pair[1]):
            resources.append(resource)
    return resources


def crossed(
    prev: Mapping[str, Any] | None, entry: Mapping[str, Any], resource: str
) -> bool:
    pair = used_and_max(entry, resource)
    if pair is None:
        return False
    if pair[0] * NEAR_PERCENT_DENOMINATOR < threshold(pair[1]):
        return False
    previous = used_and_max(prev, resource) if prev is not None else None
    if previous is None:
        return True
    return (
        previous[0] * NEAR_PERCENT_DENOMINATOR < threshold(pair[1])
        or previous[0] > pair[0]
    )


def bus_text(resource: str, used: int, maximum: int) -> str:
    _, _, russian, _ = RESOURCE_FIELDS[resource]
    return f"{russian} {used}/{maximum}"


def detail_text(resource: str, used: int, maximum: int) -> str:
    _, _, _, english = RESOURCE_FIELDS[resource]
    return f"{english} {used}/{maximum}"
