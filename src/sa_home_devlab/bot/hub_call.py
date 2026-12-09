from __future__ import annotations

from typing import Any

from sa_home_node.proto.wire import Address

from sa_home_devlab import protocol

CALL_TIMEOUT_S = 15.0


def hub_address(ctx: Any) -> Address:
    section = ctx.sections.get("devlab_hub")
    hub_node = getattr(section, "hub_node", "") if section else ""
    return Address(node=hub_node or None, service=protocol.SERVICE_NAME)


async def call_hub(ctx: Any, action: str, args: dict[str, Any]) -> dict[str, Any]:
    return await ctx.node_link.command(
        action, args, dst=hub_address(ctx), timeout=CALL_TIMEOUT_S
    )
