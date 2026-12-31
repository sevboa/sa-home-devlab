from __future__ import annotations

import argparse
import asyncio
import concurrent.futures
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from sa_home_node.plugins import CtlCommand, CtlContext
from sa_home_node.proto.client import ProtoClient
from sa_home_node.proto.wire import Address, ProtoError
from sa_home_node.services.actions import ACTION_RESTART

from sa_home_devlab import connect as connect_mod
from sa_home_devlab import protocol, snapshot
from sa_home_devlab.config import DevlabHubConfig
from sa_home_devlab.drain import drain_command
from sa_home_devlab.snapshot import (
    WAIT_INTERVAL_S,
    WAIT_TIMEOUT_S,
    WATCH_INTERVAL_S,
)
from sa_home_devlab.sqlite_backup import HUB_DB_NAME, backup_dir_for, restore_sqlite_backup


def _build_settings(ctx: CtlContext) -> SimpleNamespace:
    node = ctx.config.node
    hub = ctx.config.section("devlab_hub", DevlabHubConfig)
    swarm = SimpleNamespace(token=ctx.config.sections.get("swarm", {}).get("token", ""))
    return SimpleNamespace(node=node, devlab_hub=hub, swarm=swarm)


def _run_sync(coro):
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def _run(ctx: CtlContext, args: argparse.Namespace) -> int:
    settings = _build_settings(ctx)
    if args.devlab_command == "connect":
        return await connect_mod.connect(settings)
    if args.devlab_command == "snapshot":
        return snapshot.snapshot(settings, project=args.project, client=args.client)
    if args.devlab_command == "wait":
        return snapshot.wait_command(
            settings,
            args.devlab_names,
            interval=args.interval if args.interval is not None else WAIT_INTERVAL_S,
            timeout=args.timeout,
        )
    if args.devlab_command == "watch":
        kinds = [k.strip() for k in args.kinds.split(",") if k.strip()] or None
        return snapshot.watch_command(
            settings,
            interval=args.interval if args.interval is not None else WATCH_INTERVAL_S,
            timeout=args.timeout,
            kinds=kinds,
            jobs=args.devlab_names or None,
        )
    if args.devlab_command == "reviews":
        return snapshot.reviews_command(settings, model=args.model, since=args.since)
    if args.devlab_command == "drain":
        endpoint = ctx.endpoint
        token = ctx.token
        service_dst = Address(service=protocol.EXECUTOR_SERVICE)
        node_dst = Address(service="node")

        async def once(call):
            client = ProtoClient(endpoint, token=token)
            try:
                await client.connect()
                return await call(client)
            finally:
                await client.close()

        def park():
            return _run_sync(
                once(lambda c: c.command(protocol.ACTION_PARK, {}, dst=service_dst))
            )

        def state():
            return _run_sync(once(lambda c: c.get_state(dst=service_dst)))

        def restart():
            _run_sync(
                once(
                    lambda c: c.command(
                        ACTION_RESTART, {"name": protocol.EXECUTOR_SERVICE}, dst=node_dst
                    )
                )
            )

        code = drain_command(
            park=park,
            state=state,
            restart=restart,
            sleep=time.sleep,
            clock=time.monotonic,
            interval=args.interval if args.interval is not None else WAIT_INTERVAL_S,
            timeout=args.timeout,
        )
        if code == 0:
            print(f"Перезапущено: {protocol.EXECUTOR_SERVICE}")
        return code
    if args.devlab_command == "restore-backup":
        data_dir = Path(settings.devlab_hub.data_dir)
        backup_dir = backup_dir_for(data_dir, settings.devlab_hub.backup_dir)
        source = Path(args.devlab_names[0]) if args.devlab_names else None
        try:
            chosen, quarantined = restore_sqlite_backup(
                data_dir / HUB_DB_NAME, backup_dir, source=source
            )
        except (RuntimeError, OSError) as exc:
            print(f"Ошибка восстановления: {exc}", file=sys.stderr)
            return 1
        print(f"Восстановлено из снимка: {chosen}")
        if quarantined is not None:
            print(f"Прежний файл сохранён в: {quarantined}")
        print("Дальше: nodectl start devlab_hub")
        return 0
    if args.devlab_command == "quota-unlock":
        if len(args.devlab_names) != 1:
            print("Использование: nodectl devlab quota-unlock <имя>", file=sys.stderr)
            return 1
        model = args.devlab_names[0]
        client = ProtoClient(ctx.endpoint, token=ctx.token)
        try:
            await client.connect()
            result = await client.command(
                protocol.ACTION_QUOTA_UNLOCK,
                {protocol.FIELD_MODEL: model},
                dst=Address(service=protocol.SERVICE_NAME),
            )
        except (ProtoError, OSError) as exc:
            print(f"Ошибка снятия лимита: {exc}", file=sys.stderr)
            return 1
        finally:
            await client.close()
        print(
            f"Суточный лимит снят для {result.get(protocol.FIELD_MODEL, model)}"
            f" на {result.get(protocol.FIELD_DAY, '')}"
        )
        return 0
    if args.devlab_command in ("base", "fetch", "drop"):
        return snapshot.branch_command(
            settings,
            args.devlab_command,
            args.devlab_names,
            project=args.project,
            ref=args.ref,
        )
    return 1


def _add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "devlab_command",
        choices=(
            "connect",
            "snapshot",
            "wait",
            "watch",
            "reviews",
            "drain",
            "restore-backup",
            "quota-unlock",
            "base",
            "fetch",
            "drop",
        ),
        help="подкоманда мастерской devlab",
    )
    parser.add_argument(
        "devlab_names",
        nargs="*",
        help="имена веток / id задания",
    )
    parser.add_argument("--ref", default="HEAD", help="base: что пушить")
    parser.add_argument("--project", default="", help="проект на хабе")
    parser.add_argument("--client", default="", help="snapshot: имя клиента")
    parser.add_argument(
        "--interval",
        type=float,
        default=None,
        help="период опроса",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=WAIT_TIMEOUT_S,
        help="предел ожидания",
    )
    parser.add_argument(
        "--kinds",
        default="",
        help="watch: виды событий через запятую",
    )
    parser.add_argument("--model", default="", help="reviews: фильтр по модели")
    parser.add_argument("--since", default="", help="reviews: начальная дата ISO")


CTL_COMMANDS = (
    CtlCommand(
        name="devlab",
        help="мастерская devlab: подключение, снимки, задания, ветки",
        run=_run,
        add_arguments=_add_arguments,
    ),
)
