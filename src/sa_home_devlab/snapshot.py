from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from sa_home_devlab import limit_watch, protocol
from sa_home_devlab.connect import TOKEN_PATH, hub_url
from sa_home_devlab.reviews import format_summary, summarize

GIT_TIMEOUT_S = 300
BRANCH_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
WAIT_DONE_STATUSES = (*protocol.TERMINAL_STATUSES, protocol.STATUS_WAITING_OWNER)
WAIT_INTERVAL_S = 20.0
WAIT_TIMEOUT_S = 1800.0
WAIT_REQUEST_TIMEOUT_S = 15
WAIT_MAX_HUB_FAILURES = 3
WATCH_PAGE = 100
WATCH_PAYLOAD_CHARS = 300
WATCH_INTERVAL_S = 10.0
WAIT_DETAIL_CHARS = 300
WATCH_DEFAULT_SKIP = (protocol.MSG_STARTED, protocol.MSG_STEP_DONE)
EXIT_TIMEOUT = 124
SNAPSHOT_MESSAGE = "devlab snapshot"
SNAPSHOT_IDENTITY = {
    "GIT_AUTHOR_NAME": "devlab",
    "GIT_AUTHOR_EMAIL": "devlab@localhost",
    "GIT_COMMITTER_NAME": "devlab",
    "GIT_COMMITTER_EMAIL": "devlab@localhost",
}


class SnapshotError(Exception):
    pass


class HubUnavailable(Exception):
    pass


def _git(
    cwd: Path, *argv: str, env: dict[str, str] | None = None, secret: str = ""
) -> subprocess.CompletedProcess[str]:
    full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    try:
        result = subprocess.run(
            ["git", *argv],
            cwd=cwd,
            env=full_env,
            capture_output=True,
            text=True,
            check=False,
            timeout=GIT_TIMEOUT_S,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SnapshotError(f"git {argv[0]}: {type(exc).__name__}") from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        if secret:
            detail = detail.replace(secret, "***")
        raise SnapshotError(f"git {argv[0]} завершился с кодом {result.returncode}: {detail}")
    return result


def repo_root(cwd: Path) -> Path:
    try:
        return Path(_git(cwd, "rev-parse", "--show-toplevel").stdout.strip())
    except SnapshotError as exc:
        raise SnapshotError("текущий каталог не git-репозиторий") from exc


def head_commit(root: Path) -> str:
    try:
        return _git(root, "rev-parse", "--verify", "HEAD^{commit}").stdout.strip()
    except SnapshotError as exc:
        raise SnapshotError("в репозитории нет коммитов: снимок строится от HEAD") from exc


def project_name(root: Path, override: str = "") -> str:
    if override:
        return override
    return root.name


def client_name(settings, override: str = "") -> str:
    return override or settings.node.id


def create_snapshot(root: Path) -> str:
    head = head_commit(root)
    with tempfile.TemporaryDirectory(prefix="devlab-snapshot-") as tmp:
        env = {"GIT_INDEX_FILE": str(Path(tmp) / "index"), **SNAPSHOT_IDENTITY}
        _git(root, "read-tree", head, env=env)
        _git(root, "add", "-A", env=env)
        tree = _git(root, "write-tree", env=env).stdout.strip()
        return _git(
            root, "commit-tree", tree, "-p", head, "-m", SNAPSHOT_MESSAGE, env=env
        ).stdout.strip()


def branch_name(client: str, commit: str) -> str:
    return f"{protocol.TEST_BRANCH_PREFIX}{client}/{int(time.time())}-{commit[:7]}"


def hub_env(token: str) -> dict[str, str]:
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Bearer {token}",
    }


def hub_remote(url: str, project: str) -> str:
    return f"{url}{protocol.HTTP_GIT_PREFIX}{project}.git"


def push_snapshot(root: Path, url: str, token: str, project: str, commit: str, branch: str) -> None:
    _git(
        root,
        "push",
        "--no-verify",
        "--quiet",
        hub_remote(url, project),
        f"{commit}:refs/heads/{branch}",
        env=hub_env(token),
        secret=token,
    )


def check_branch_name(branch: str, prefix: str) -> str:
    name = branch.removeprefix(prefix)
    if not BRANCH_NAME.fullmatch(name):
        raise SnapshotError(f"имя {branch!r}: допустимы a-z, 0-9, точка, дефис, подчёркивание")
    return prefix + name


def push_base(root: Path, url: str, token: str, project: str, name: str, ref: str) -> str:
    branch = check_branch_name(name, protocol.BASE_BRANCH_PREFIX)
    commit = _git(root, "rev-parse", "--verify", f"{ref}^{{commit}}").stdout.strip()
    _git(
        root,
        "push",
        "--no-verify",
        "--quiet",
        "--force",
        hub_remote(url, project),
        f"{commit}:refs/heads/{branch}",
        env=hub_env(token),
        secret=token,
    )
    return branch


def fetch_agent(root: Path, url: str, token: str, project: str, job_id: str) -> str:
    branch = check_branch_name(job_id, protocol.AGENT_BRANCH_PREFIX)
    local = f"refs/devlab/{branch}"
    _git(
        root,
        "fetch",
        "--quiet",
        hub_remote(url, project),
        f"+refs/heads/{branch}:{local}",
        env=hub_env(token),
        secret=token,
    )
    return local


def agent_archive_refspecs(
    root: Path, url: str, token: str, project: str, branch: str
) -> list[str]:
    result = _git(
        root,
        "ls-remote",
        hub_remote(url, project),
        f"refs/heads/{branch}",
        f"refs/heads/{protocol.ARCHIVE_BRANCH_PREFIX}{branch}",
        env=hub_env(token),
        secret=token,
    )
    shas = {
        line.split("\t")[1]: line.split("\t")[0] for line in result.stdout.splitlines() if line
    }
    sha = shas.get(f"refs/heads/{branch}", "")
    if not sha:
        raise SnapshotError(f"ветки {branch} нет на хабе, архивировать нечего")
    archive = f"refs/heads/{protocol.ARCHIVE_BRANCH_PREFIX}{branch}"
    archived = shas.get(archive, "")
    if not archived:
        return [f"{sha}:{archive}"]
    if archived == sha:
        return []
    raise SnapshotError(f"архив {archive} расходится с веткой {branch}, не пушится")


def drop_branches(root: Path, url: str, token: str, project: str, branches: list[str]) -> None:
    refspecs = []
    for branch in branches:
        prefix = next(
            (
                p
                for p in (protocol.AGENT_BRANCH_PREFIX, protocol.BASE_BRANCH_PREFIX)
                if branch.startswith(p)
            ),
            "",
        )
        if not prefix:
            raise SnapshotError(f"удалять можно только agent/* и base/*, не {branch!r}")
        name = check_branch_name(branch, prefix)
        if prefix == protocol.AGENT_BRANCH_PREFIX:
            refspecs.extend(agent_archive_refspecs(root, url, token, project, name))
        refspecs.append(f":refs/heads/{name}")
    _git(
        root,
        "push",
        "--no-verify",
        "--quiet",
        hub_remote(url, project),
        *refspecs,
        env=hub_env(token),
        secret=token,
    )


def read_token(token_path: str) -> str:
    path = Path(token_path).expanduser()
    try:
        token = path.read_text().strip()
    except OSError as exc:
        raise SnapshotError(f"токен {path} не прочитан: выполни `nodectl devlab connect`") from exc
    if not token:
        raise SnapshotError(f"токен {path} пуст: выполни `nodectl devlab connect`")
    return token


def snapshot(
    settings,
    *,
    project: str = "",
    client: str = "",
    cwd: Path | None = None,
    token_path: str = TOKEN_PATH,
) -> int:
    try:
        root = repo_root(cwd or Path.cwd())
        name = project_name(root, project)
        owner = client_name(settings, client)
        token = read_token(token_path)
        commit = create_snapshot(root)
        branch = branch_name(owner, commit)
        push_snapshot(root, hub_url(settings), token, name, commit, branch)
    except SnapshotError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print(f"проект {name}, коммит {commit[:12]}", file=sys.stderr)
    print(branch)
    return 0


def branch_command(
    settings,
    action: str,
    names: list[str],
    *,
    project: str = "",
    ref: str = "HEAD",
    cwd: Path | None = None,
    token_path: str = TOKEN_PATH,
) -> int:
    try:
        if not names:
            raise SnapshotError("не указано имя ветки")
        root = repo_root(cwd or Path.cwd())
        name = project_name(root, project)
        token = read_token(token_path)
        url = hub_url(settings)
        if action == "base":
            result = [push_base(root, url, token, name, names[0], ref)]
        elif action == "fetch":
            result = [fetch_agent(root, url, token, name, names[0])]
        else:
            drop_branches(root, url, token, name, names)
            result = []
    except SnapshotError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    print(f"проект {name}", file=sys.stderr)
    for line in result:
        print(line)
    return 0


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


HUB_OPENER = urllib.request.build_opener(NoRedirect)


def call_tool(url: str, token: str, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    body = {
        "jsonrpc": protocol.MCP_JSONRPC,
        "id": 1,
        "method": protocol.MCP_METHOD_TOOLS_CALL,
        "params": {"name": name, "arguments": arguments},
    }
    request = urllib.request.Request(
        url + protocol.HTTP_MCP_PATH,
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with HUB_OPENER.open(request, timeout=WAIT_REQUEST_TIMEOUT_S) as resp:
            reply = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise SnapshotError(
                f"хаб отклонил токен (HTTP {exc.code}): `nodectl devlab connect`"
            ) from exc
        raise HubUnavailable(f"HTTP {exc.code}") from exc
    except (OSError, ValueError) as exc:
        raise HubUnavailable(type(exc).__name__) from exc
    if not isinstance(reply, dict):
        raise HubUnavailable("ответ хаба не объект")
    if protocol.FIELD_ERROR in reply:
        error = reply[protocol.FIELD_ERROR]
        message = error.get("message") if isinstance(error, dict) else None
        raise SnapshotError(f"хаб: {message or 'ошибка JSON-RPC'}")
    result = reply.get("result") or {}
    try:
        text = result["content"][0]["text"]
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise HubUnavailable("неожиданный ответ хаба") from exc
    if not isinstance(text, str):
        raise HubUnavailable("неожиданный ответ хаба")
    if result.get("isError") is True:
        raise SnapshotError(f"хаб: {text}")
    try:
        view = json.loads(text)
    except ValueError as exc:
        raise HubUnavailable("ответ хаба не JSON") from exc
    if not isinstance(view, dict):
        raise HubUnavailable("ответ хаба не объект")
    return view


def call_status(url: str, token: str, job_id: str) -> dict[str, Any]:
    return call_tool(url, token, protocol.TOOL_STATUS, {"id": job_id, protocol.FIELD_PEEK: True})


WAIT_EVENTS_BY_STATUS = {
    protocol.STATUS_DONE: protocol.MSG_DONE,
    protocol.STATUS_FAILED: protocol.MSG_FAILED,
    protocol.STATUS_STOPPED: protocol.MSG_STOPPED,
    protocol.STATUS_WAITING_OWNER: protocol.MSG_QUESTION,
}
WAIT_DETAIL_FIELDS_BY_STATUS = {
    protocol.STATUS_DONE: None,
    protocol.STATUS_FAILED: "reason",
    protocol.STATUS_STOPPED: "reason",
    protocol.STATUS_WAITING_OWNER: protocol.FIELD_QUESTION,
}


def stalled_activity_line(job_id: str, view: dict[str, Any]) -> str:
    idle_s = view.get(protocol.FIELD_IDLE_S)
    line: dict[str, Any] = {
        "id": job_id,
        "status": view.get("status") or "unknown",
        "event": protocol.MSG_STALLED,
    }
    if idle_s is not None:
        line["detail"] = f"no steps for {int(idle_s) // 60} min"
    return json.dumps(line, ensure_ascii=False)


def wait_summary(job_id: str, view: dict[str, Any]) -> str:
    line: dict[str, Any] = {"id": job_id, "status": view.get("status") or "unknown"}
    if view.get("result") is not None:
        line["result"] = view["result"]
    return json.dumps(line, ensure_ascii=False)


def round_event_lines(
    views: dict[str, dict[str, Any]],
    stalled_seen: set[str],
    near_limit_seen: dict[str, set[str]],
    first_round: bool,
) -> list[tuple[bool, str]]:
    lines: list[tuple[bool, str]] = []
    for job_id, view in views.items():
        status = view.get("status") or "unknown"
        if WAIT_EVENTS_BY_STATUS.get(status):
            stalled_seen.discard(job_id)
            near_limit_seen.pop(job_id, None)
            lines.append((False, wait_event_line(job_id, view)))
            continue
        near_limit = view.get(protocol.FIELD_NEAR_LIMIT) or []
        seen_resources = near_limit_seen.setdefault(job_id, set())
        fresh = [resource for resource in near_limit if resource not in seen_resources]
        seen_resources.clear()
        seen_resources.update(near_limit)
        if fresh:
            lines.append((first_round, limit_activity_line(job_id, view)))
        if view.get(protocol.FIELD_ACTIVITY) == protocol.MSG_STALLED:
            if job_id in stalled_seen:
                continue
            stalled_seen.add(job_id)
            lines.append((first_round, stalled_activity_line(job_id, view)))
            continue
        stalled_seen.discard(job_id)
    return lines


def limit_activity_line(job_id: str, view: dict[str, Any]) -> str:
    details = []
    for resource in view.get(protocol.FIELD_NEAR_LIMIT) or []:
        pair = limit_watch.used_and_max(view, resource)
        if pair is not None:
            details.append(limit_watch.detail_text(resource, pair[0], pair[1]))
    line: dict[str, Any] = {
        "id": job_id,
        "status": view.get("status") or "unknown",
        "event": protocol.MSG_LIMIT,
        "detail": ", ".join(details),
    }
    return json.dumps(line, ensure_ascii=False)


def wait_event_line(job_id: str, view: dict[str, Any]) -> str:
    status = view.get("status") or "unknown"
    event = WAIT_EVENTS_BY_STATUS.get(status, protocol.MSG_QUESTION)
    if status == protocol.STATUS_WAITING_OWNER and view.get(protocol.FIELD_CRANE):
        event = protocol.MSG_CRANE
    line: dict[str, Any] = {"id": job_id, "status": status, "event": event}
    detail_field = WAIT_DETAIL_FIELDS_BY_STATUS.get(status)
    if detail_field and view.get(detail_field):
        line["detail"] = str(view[detail_field])[:WAIT_DETAIL_CHARS]
    if view.get("result") is not None:
        line["result"] = view["result"]
    return json.dumps(line, ensure_ascii=False)


def wait_command(
    settings,
    job_ids: Collection[str],
    *,
    interval: float = WAIT_INTERVAL_S,
    timeout: float = WAIT_TIMEOUT_S,
    token_path: str = TOKEN_PATH,
    poll: Callable[[str, str, str], dict[str, Any]] = call_status,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    try:
        if not job_ids:
            raise SnapshotError("не указан id задания")
        if interval <= 0 or timeout <= 0:
            raise SnapshotError("--interval и --timeout должны быть больше нуля")
        token = read_token(token_path)
        url = hub_url(settings)
    except SnapshotError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    pending = list(dict.fromkeys(job_ids))
    deadline = clock() + timeout
    failures = 0
    successful_rounds = 0
    views: dict[str, dict[str, Any]] = {}
    stalled_seen: set[str] = set()
    near_limit_seen: dict[str, set[str]] = {}
    while True:
        try:
            for job_id in pending:
                views[job_id] = poll(url, token, job_id)
            failures = 0
            successful_rounds += 1
        except HubUnavailable as exc:
            failures += 1
            if failures >= WAIT_MAX_HUB_FAILURES:
                print(f"Ошибка: хаб недоступен {failures} опроса подряд: {exc}", file=sys.stderr)
                return 1
        except SnapshotError as exc:
            print(f"Ошибка: {str(exc).replace(token, '***')}", file=sys.stderr)
            return 1
        else:
            lines = round_event_lines(views, stalled_seen, near_limit_seen, successful_rounds == 1)
            if any(not to_stderr for to_stderr, _ in lines):
                for to_stderr, line in lines:
                    if to_stderr:
                        print(line, file=sys.stderr, flush=True)
                    else:
                        print(line, flush=True)
                return 0
            for _, line in lines:
                print(line, file=sys.stderr, flush=True)
        remaining = deadline - clock()
        if remaining <= 0:
            print(f"Тайм-аут {timeout:g} с: задания не завершились", file=sys.stderr)
            for job_id in pending:
                print(wait_summary(job_id, views.get(job_id, {})), flush=True)
            return EXIT_TIMEOUT
        sleep(min(interval, remaining))


def watch_line(message: dict[str, Any]) -> str:
    payload = json.dumps(message["payload"], ensure_ascii=False)[:WATCH_PAYLOAD_CHARS]
    return json.dumps(
        {
            "seq": message["seq"],
            "job_id": message["job_id"],
            "kind": message["kind"],
            "payload": payload,
        },
        ensure_ascii=False,
    )


def watch_query(cursor: int, kinds: Collection[str] | None, job_id: str | None) -> dict[str, Any]:
    query: dict[str, Any] = {"since": cursor, "unread": False, "limit": WATCH_PAGE}
    if job_id is not None:
        query[protocol.FIELD_JOB_ID] = job_id
    if kinds is not None:
        query["kinds"] = list(kinds)
    return query


def watch_wants(kind: str, kinds: Collection[str] | None) -> bool:
    return kind in kinds if kinds is not None else kind not in WATCH_DEFAULT_SKIP


def watch_command(
    settings,
    *,
    interval: float = WATCH_INTERVAL_S,
    timeout: float = WAIT_TIMEOUT_S,
    kinds: Collection[str] | None = None,
    jobs: Collection[str] | None = None,
    token_path: str = TOKEN_PATH,
    call: Callable[[str, str, str, dict[str, Any]], dict[str, Any]] = call_tool,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> int:
    try:
        if interval <= 0 or timeout <= 0:
            raise SnapshotError("--interval и --timeout должны быть больше нуля")
        token = read_token(token_path)
        url = hub_url(settings)
    except SnapshotError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    watched = list(dict.fromkeys(jobs)) if jobs else [""]
    cursors: dict[str, int] = {}
    deadline = clock() + timeout
    failures = 0
    while True:
        try:
            for job_id in watched:
                printed_seq = 0
                while True:
                    reply = call(
                        url,
                        token,
                        protocol.TOOL_INBOX,
                        watch_query(cursors.get(job_id, 0), kinds, job_id or None),
                    )
                    messages = reply.get(protocol.FIELD_MESSAGES) or []
                    cursors[job_id] = reply.get(protocol.FIELD_CURSOR, cursors.get(job_id, 0))
                    for message in messages:
                        if not message.get("read") and watch_wants(message["kind"], kinds):
                            print(watch_line(message), flush=True)
                            printed_seq = max(printed_seq, message["seq"])
                    if len(messages) < WATCH_PAGE or clock() > deadline:
                        break
                if not job_id and printed_seq:
                    call(url, token, protocol.TOOL_ACK, {"upto": printed_seq})
            failures = 0
        except HubUnavailable as exc:
            failures += 1
            if failures >= WAIT_MAX_HUB_FAILURES:
                print(f"Ошибка: хаб недоступен {failures} опроса подряд: {exc}", file=sys.stderr)
                return 1
        except SnapshotError as exc:
            print(f"Ошибка: {str(exc).replace(token, '***')}", file=sys.stderr)
            return 1
        if clock() > deadline:
            return 0
        sleep(min(interval, max(deadline - clock(), 0.001)))


def reviews_command(
    settings,
    *,
    model: str = "",
    since: str = "",
    token_path: str = TOKEN_PATH,
    call: Callable[[str, str, str, dict[str, Any]], dict[str, Any]] = call_tool,
) -> int:
    try:
        token = read_token(token_path)
        url = hub_url(settings)
    except SnapshotError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    arguments: dict[str, Any] = {}
    if model:
        arguments["model"] = model
    if since:
        arguments["since"] = since
    try:
        reply = call(url, token, protocol.TOOL_REVIEWS, arguments)
    except HubUnavailable as exc:
        print(f"Ошибка: хаб недоступен: {exc}", file=sys.stderr)
        return 1
    except SnapshotError as exc:
        print(f"Ошибка: {str(exc).replace(token, '***')}", file=sys.stderr)
        return 1
    reviews = reply.get("reviews") or []
    summary = summarize(reviews)
    print(format_summary(summary))
    return 0
