from __future__ import annotations

import asyncio
import hashlib
import logging
import shutil
from dataclasses import replace
from pathlib import Path, PurePosixPath

from sa_home_node.content import ContentError

from sa_home_devlab import protocol, task_template
from sa_home_devlab.agent.adapters import CallAdapter, resolve_call_adapter
from sa_home_devlab.agent.context import estimate_tokens
from sa_home_devlab.agent.loop_state import AgentLimits
from sa_home_devlab.agent.prompt_texts import PromptTextsMissing, prompt_text
from sa_home_devlab.agent.repo import AgentRepo, agent_author
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spend import JobSpend
from sa_home_devlab.config import DevlabProfileConfig
from sa_home_devlab.executor.agent_state import (
    AGENT_DIR,
    BASE_DIR,
    GIT_DIR,
    MIRROR_DIR,
    WORK_DIR,
    JobRun,
)
from sa_home_devlab.executor.mirror import ProjectMirror, check_project_name, remote_url
from sa_home_devlab.executor.prompt_parts import PromptIncludeLoop, read_with_parts
from sa_home_devlab.executor.routing import Catalog, CatalogEntry, ModelPassport, resolve_passport
from sa_home_devlab.executor.spec import ProjectSpec, read_external_rule
from sa_home_devlab.wire import Job

log = logging.getLogger(__name__)

REMOTE_FORBIDDEN_REASON = (
    "модель {model!r} внешняя, а проект запрещает внешние модели (allow_remote_models = false)"
)
MODEL_MISSING_REASON = "модели {model!r} нет на живых шлюзах"
PROMPT_SET_MISSING_REASON = "набор промптов {prompt_set!r} для модели {model!r} недоступен ({missing})"
UNKNOWN_PROFILE_REASON = (
    "роль {name!r} не заведена: нет раздела [devlab.agent_profiles.{name}] в настройках исполнителя"
)
CATALOG_WINDOW_SHARE = 0.9


def rules_hint(rules: list[tuple[str, str]]) -> str:
    if not rules:
        return ""
    sizes = ", ".join(
        f"{name}: {len(text)} симв. (~{estimate_tokens(text)} ток.)" for name, text in rules
    )
    return f"; файлы правил: {sizes}"


def window_tokens(entries: list[CatalogEntry], local_cap: int) -> int:
    windows = [
        local_cap
        if entry.context <= 0
        else int(entry.context * CATALOG_WINDOW_SHARE)
        if entry.remote
        else min(int(entry.context * CATALOG_WINDOW_SHARE), local_cap)
        for entry in entries
    ]
    return min(windows, default=local_cap)


def token_ceiling(entries: list[CatalogEntry], max_tokens: int) -> int:
    if entries and all(entry.free and entry.remote for entry in entries):
        return 0
    return max_tokens


def read_profile_file(name: str, label: str, configured: str) -> str | None:
    if not configured:
        return None
    path = Path(configured).expanduser()
    try:
        return read_with_parts(path)
    except (OSError, UnicodeDecodeError, PromptIncludeLoop) as exc:
        raise ModelUnavailable(f"профиль {name}: {label} {path} не читается: {exc}") from None


class ModelUnavailable(Exception):
    pass


def check_prompt_set(model: str, passport: ModelPassport) -> None:
    keys = [f"{passport.prompt_set}/intro", f"{passport.prompt_set}/reminder"]
    if passport.include_setting:
        keys.append(f"{passport.prompt_set}/setting")
    for key in keys:
        try:
            prompt_text(key)
        except (ContentError, FileNotFoundError, KeyError, PromptTextsMissing) as exc:
            raise ModelUnavailable(
                PROMPT_SET_MISSING_REASON.format(
                    prompt_set=passport.prompt_set, model=model, missing=f"{key} ({exc})"
                )
            ) from None


def write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def effective_call_adapter(
    profile: DevlabProfileConfig | None, passport: ModelPassport
) -> str:
    if profile is None or not profile.code_mode:
        return protocol.CALL_ADAPTER_TOOL
    if profile.call_adapter is not None:
        return profile.call_adapter
    if passport.call_adapter != protocol.DEFAULT_CALL_ADAPTER:
        return passport.call_adapter
    return profile.protocol or passport.call_adapter


def resolve_adapter(model: str, adapter_name: str) -> CallAdapter:
    try:
        return resolve_call_adapter(adapter_name)
    except ValueError as exc:
        raise ModelUnavailable(f"модель {model!r}: {exc}") from None


def profile_of(
    profiles: dict[str, DevlabProfileConfig], job: Job
) -> tuple[str, DevlabProfileConfig | None]:
    name = job.params.get(protocol.PARAM_PROFILE, protocol.DEFAULT_PROFILE)
    if name not in profiles and name != protocol.DEFAULT_PROFILE:
        raise ModelUnavailable(UNKNOWN_PROFILE_REASON.format(name=name))
    return name, profiles.get(name)


def job_root(work_dir: Path, job_id: str) -> Path:
    return work_dir / AGENT_DIR / job_id


def make_mirror(job: Job, root: Path, hub_url: str, token: str) -> ProjectMirror:
    name = check_project_name(job.project)
    return ProjectMirror(root / MIRROR_DIR, remote_url(hub_url, name), token)


def make_repo(run: JobRun, push_interval_s: float) -> AgentRepo:
    job = run.job
    return AgentRepo(
        run.mirror,
        run.root / WORK_DIR,
        run.root / GIT_DIR,
        job.id,
        agent_author(job.model),
        push_interval_s=push_interval_s,
        base_branch=job.base_branch,
    )


def role_text(name: str, profile: DevlabProfileConfig | None) -> str | None:
    if profile is None or not profile.prompt_file:
        return None
    role = read_profile_file(name, "файл роли", profile.prompt_file)
    if not profile.plan_check:
        return role
    return f"{role}\n\n{task_template.architect_section()}"


def code_mode_overrides(
    name: str, profile: DevlabProfileConfig | None
) -> tuple[str | None, str | None]:
    if profile is None or not profile.code_mode:
        return None, None
    intro = read_profile_file(name, "файл вводного текста", profile.intro_file)
    reminder = read_profile_file(name, "файл напоминания", profile.reminder_file)
    return intro, reminder


def limits_for(
    base_limits: AgentLimits,
    spend: JobSpend,
    entries: list[CatalogEntry],
    profile: DevlabProfileConfig | None = None,
) -> AgentLimits:
    limits = base_limits
    factor = 1 + spend.extensions
    if profile is not None and profile.max_steps is not None:
        limits = replace(limits, max_steps=profile.max_steps)
    if profile is not None and profile.max_wall_s is not None:
        limits = replace(limits, max_wall_s=profile.max_wall_s)
    if profile is not None and profile.max_tokens is not None:
        limits = replace(limits, max_tokens=profile.max_tokens)
    if profile is not None:
        limits = replace(
            limits,
            quick_steps=profile.quick_steps,
            quick_params=dict(profile.quick_params),
            params=dict(profile.params),
            max_red_runs=0 if profile.expect_red else limits.max_red_runs,
        )
    return replace(
        limits,
        context_tokens=window_tokens(entries, limits.context_tokens),
        max_cost_usd=limits.max_cost_usd * factor,
        max_tokens=token_ceiling(entries, limits.max_tokens) * factor,
    )


async def check_model(
    catalog: Catalog, job: Job, project: ProjectSpec, *, code_mode: bool = False
) -> list[CatalogEntry]:
    entries = await catalog.entries(job.model)
    if not entries:
        raise ModelUnavailable(MODEL_MISSING_REASON.format(model=job.model))
    if not project.agent.allow_remote_models and any(e.remote for e in entries):
        raise ModelUnavailable(REMOTE_FORBIDDEN_REASON.format(model=job.model))
    is_external = any(e.kind == protocol.MODEL_KIND_EXTERNAL for e in entries)
    if not code_mode and not is_external:
        check_prompt_set(job.model, resolve_passport(entries))
    return entries


async def baseline(run: JobRun, base: str) -> dict[str, str]:
    target = run.root / BASE_DIR
    shutil.rmtree(target, ignore_errors=True)
    await run.mirror.export(base, target)
    return await asyncio.to_thread(LocalSandbox(target).snapshot)


async def prepare_review_diff(
    run: JobRun,
    repo: AgentRepo,
    base_dir: Path,
    baseline: dict[str, str],
    *,
    resumed: bool = False,
) -> str:
    compare_ref = run.job.params.get(protocol.PARAM_COMPARE_REF, "")
    if not isinstance(compare_ref, str) or not compare_ref.strip():
        return ""
    rel = f"{protocol.REVIEW_DIFF_DIR}/{run.job.id}.diff"
    existing = repo.workdir / rel
    if resumed and existing.is_file():
        patch = await asyncio.to_thread(existing.read_bytes)
        await asyncio.to_thread(write_bytes, base_dir / rel, patch)
    else:
        patch = await run.mirror.diff_refs(compare_ref.strip(), repo.base)
        await asyncio.to_thread(write_bytes, existing, patch)
        await asyncio.to_thread(write_bytes, base_dir / rel, patch)
    baseline[rel] = hashlib.sha256(patch).hexdigest()
    await repo.exclude_path(rel)
    return rel


def _rule_names(name: str, family: str) -> list[str]:
    rule = PurePosixPath(name)
    own = [str(rule.with_name(f"{rule.stem}.{family}{rule.suffix}"))] if family else []
    return [*own, name]


async def read_rules(
    run: JobRun,
    project: ProjectSpec,
    base: str,
    external: Path | None,
    specs_dir: Path | None,
    family: str = "",
) -> list[tuple[str, str]]:
    async def read(name: str) -> bytes | None:
        if external is None or specs_dir is None:
            return await run.mirror.read_file(base, name)
        return read_external_rule(specs_dir, name)

    rules = []
    for configured in project.agent.rules:
        for name in _rule_names(configured, family):
            data = await read(name)
            if data is not None:
                text = data.decode("utf-8", errors="replace")
                log.info("Файл правил %s: %d симв.", name, len(text))
                rules.append((configured, text))
                break
    return rules
