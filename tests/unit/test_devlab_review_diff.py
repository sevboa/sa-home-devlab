from __future__ import annotations

import hashlib
import sys
from typing import Any

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.prompt import REVIEW_DIFF_TITLE, build_task
from sa_home_devlab.agent.repo import AgentRepo, agent_author
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.tools_host import DIFF_EMPTY
from sa_home_devlab.config import DevlabProfileConfig
from sa_home_devlab.executor import agent_job_setup, agent_state
from sa_home_devlab.executor import agent_worker as agent_worker_module
from sa_home_devlab.executor.mirror import ProjectMirror, remote_url
from sa_home_devlab.hub import mcp_core, mcp_jobs
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.tool_texts import TOOLS_LANGS, load_catalog
from tests.unit.support import hub_env
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.support.hub_env import (
    CLIENT,
    PROJECT,
    arun_git,
    git_auth,
    hub_branch,
    run_git,
    tracked_files,
)
from tests.unit.test_devlab_agent_worker import MODEL, make_worker

env = hub_env.env
BEFORE = "base/before"
AFTER = "base/after"
REVIEW_SPEC = (
    b'[test]\ncmd = "sh test.sh"\ntimeout_s = 60\n'
    b'[agent]\nrules = ["RULES.md"]\nforbidden_paths = ["test.sh"]\n'
)
BEFORE_FILES = {
    ".devlab.toml": REVIEW_SPEC,
    "RULES.md": b"rule\n",
    "test.sh": b"true\n",
    "src/app.py": b"VALUE = 1\n",
}
AFTER_FILES = {
    "src/app.py": b"VALUE = 2\n",
}


async def push_review_refs(env) -> None:
    work = env.tmp_path / "review-src"
    work.mkdir()
    assert run_git(work, "init", "-q", "-b", "main").returncode == 0
    for name, data in BEFORE_FILES.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert run_git(work, "add", "-A").returncode == 0
    assert run_git(work, "commit", "-q", "-m", "before").returncode == 0
    first = await arun_git(
        work, *git_auth(env.client_token), "push", env.git_url, f"main:refs/heads/{BEFORE}"
    )
    assert first.returncode == 0, first.stderr
    for name, data in AFTER_FILES.items():
        path = work / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert run_git(work, "add", "-A").returncode == 0
    assert run_git(work, "commit", "-q", "-m", "after").returncode == 0
    second = await arun_git(
        work, *git_auth(env.client_token), "push", env.git_url, f"main:refs/heads/{AFTER}"
    )
    assert second.returncode == 0, second.stderr


def make_mirror(env, name: str = "review-mirror.git") -> ProjectMirror:
    return ProjectMirror(
        env.tmp_path / name,
        remote_url(env.hub_url, PROJECT),
        env.executor_token,
    )


async def test_hub_queue_submit_persists_valid_compare_ref(env):
    job = await env.store.queue.submit(
        CLIENT,
        PROJECT,
        MODEL,
        "task",
        base_branch=AFTER,
        compare_ref=f"  {BEFORE}  ",
    )
    assert job.params[protocol.PARAM_COMPARE_REF] == BEFORE


@pytest.mark.parametrize("compare_ref", ["", "   "])
async def test_hub_queue_submit_omits_empty_compare_ref(env, compare_ref):
    job = await env.store.queue.submit(
        CLIENT,
        PROJECT,
        MODEL,
        "task",
        base_branch=AFTER,
        compare_ref=compare_ref,
    )
    assert protocol.PARAM_COMPARE_REF not in job.params


@pytest.mark.parametrize("bad_ref", ["-bad", "a..b", "bad~1", "bad ref"])
async def test_hub_queue_submit_rejects_invalid_compare_ref(env, bad_ref):
    with pytest.raises(HubError) as exc_info:
        await env.store.queue.submit(
            CLIENT,
            PROJECT,
            MODEL,
            "task",
            base_branch=AFTER,
            compare_ref=bad_ref,
        )
    assert exc_info.value.phrase.key == "ref_name_invalid"


async def test_mcp_submit_persists_valid_compare_ref(env):
    await push_review_refs(env)
    data = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project=PROJECT,
        model=MODEL,
        goal="review",
        bounds="read only",
        base_branch=AFTER,
        compare_ref=BEFORE,
    )
    job_id = data["job"]["id"]
    assert data["job"]["params"][protocol.PARAM_COMPARE_REF] == BEFORE
    assert (await env.store.queue.lookup.get_job(job_id)).params[protocol.PARAM_COMPARE_REF] == BEFORE


@pytest.mark.parametrize("compare_ref", ["", "   "])
async def test_mcp_submit_omits_empty_compare_ref(env, compare_ref):
    await push_review_refs(env)
    data = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project=PROJECT,
        model=MODEL,
        goal="review",
        bounds="read only",
        base_branch=AFTER,
        compare_ref=compare_ref,
    )
    assert protocol.PARAM_COMPARE_REF not in data["job"]["params"]


@pytest.mark.parametrize("bad_ref", ["-bad", "a..b", "bad~1", "bad ref"])
async def test_mcp_submit_rejects_invalid_compare_ref(env, bad_ref):
    await push_review_refs(env)
    ctx = mcp_core.Context(env.store, CLIENT)
    with pytest.raises(HubError) as exc_info:
        await mcp_jobs.submit(
            ctx,
            project=PROJECT,
            model=MODEL,
            goal="review",
            bounds="read only",
            base_branch=AFTER,
            compare_ref=bad_ref,
        )
    assert exc_info.value.phrase.key == "ref_name_invalid"


async def test_mcp_submit_rejects_missing_compare_ref(env):
    await push_review_refs(env)
    ctx = mcp_core.Context(env.store, CLIENT)
    with pytest.raises(HubError) as exc_info:
        await mcp_jobs.submit(
            ctx,
            project=PROJECT,
            model=MODEL,
            goal="review",
            bounds="read only",
            base_branch=AFTER,
            compare_ref="base/missing",
        )
    assert exc_info.value.phrase.key == "ref_missing"


@pytest.mark.parametrize("compare_ref", [AFTER, BEFORE], ids=["newer", "same"])
async def test_mcp_submit_rejects_a_review_without_changes(env, compare_ref):
    await push_review_refs(env)
    ctx = mcp_core.Context(env.store, CLIENT)
    with pytest.raises(HubError) as exc_info:
        await mcp_jobs.submit(
            ctx,
            project=PROJECT,
            model=MODEL,
            goal="review",
            bounds="read only",
            base_branch=BEFORE,
            compare_ref=compare_ref,
        )
    assert exc_info.value.phrase.key == "review_diff_empty"


async def test_mcp_submit_rejects_tag_compare_ref(env):
    await push_review_refs(env)
    work = env.tmp_path / "review-src"
    sha = run_git(work, "rev-parse", "HEAD").stdout.strip()
    bare = env.store.git_root / f"{PROJECT}.git"
    assert run_git(bare, "update-ref", "refs/tags/v1.0.0", sha).returncode == 0
    ctx = mcp_core.Context(env.store, CLIENT)
    with pytest.raises(HubError) as exc_info:
        await mcp_jobs.submit(
            ctx,
            project=PROJECT,
            model=MODEL,
            goal="review",
            bounds="read only",
            base_branch=AFTER,
            compare_ref="v1.0.0",
        )
    assert exc_info.value.phrase.key == "ref_missing"


@pytest.mark.parametrize("lang", TOOLS_LANGS)
def test_tool_catalogs_describe_compare_ref(lang):
    catalog = load_catalog(lang)
    description = catalog["tools"][protocol.TOOL_SUBMIT]["params"][protocol.PARAM_COMPARE_REF]
    assert isinstance(description, str) and description.strip()


async def test_project_mirror_diff_refs_returns_unified_diff(env):
    await push_review_refs(env)
    mirror = make_mirror(env)
    await mirror.fetch()
    target_sha = await mirror.resolve(AFTER)
    patch = (await mirror.diff_refs(BEFORE, target_sha)).decode("utf-8")
    assert "src/app.py" in patch
    assert "-VALUE = 1" in patch
    assert "+VALUE = 2" in patch


async def test_agent_repo_exclude_path_creates_and_is_idempotent(tmp_path):
    git_dir = tmp_path / "repo-git"
    mirror = ProjectMirror(tmp_path / "mirror.git", "http://127.0.0.1/demo.git", "tok")
    repo = AgentRepo(mirror, tmp_path / "work", git_dir, "j1", agent_author(MODEL))
    rel = f"{protocol.REVIEW_DIFF_DIR}/j1.diff"
    await repo.exclude_path(rel)
    await repo.exclude_path(rel)
    exclude_file = git_dir / "info" / "exclude"
    assert exclude_file.is_file()
    assert exclude_file.read_text(encoding="utf-8").splitlines() == [f"/{rel}"]


@pytest.mark.parametrize("empty_path", ["", "/"])
async def test_agent_repo_exclude_path_ignores_empty_and_root(tmp_path, empty_path):
    git_dir = tmp_path / "repo-git"
    mirror = ProjectMirror(tmp_path / "mirror.git", "http://127.0.0.1/demo.git", "tok")
    repo = AgentRepo(mirror, tmp_path / "work", git_dir, "j1", agent_author(MODEL))
    await repo.exclude_path(empty_path)
    exclude_file = git_dir / "info" / "exclude"
    assert not exclude_file.exists()


async def test_prepare_review_diff_preserves_existing_on_resumed_run(env, monkeypatch):
    make_worker(env, ScriptedChatModel())
    job = await env.store.queue.submit(
        CLIENT,
        PROJECT,
        MODEL,
        "review",
        base_branch=AFTER,
        compare_ref=BEFORE,
    )
    root = env.tmp_path / "resume-run"
    root.mkdir()
    (root / agent_state.DIALOG_FILE).write_text("{}", encoding="utf-8")
    mirror = make_mirror(env)
    run = agent_state.JobRun(job, root, mirror)
    workdir = root / agent_state.WORK_DIR
    git_dir = root / agent_state.GIT_DIR
    base_dir = root / agent_state.BASE_DIR
    repo = AgentRepo(mirror, workdir, git_dir, job.id, agent_author(MODEL))
    rel = f"{protocol.REVIEW_DIFF_DIR}/{job.id}.diff"
    existing = workdir / rel
    existing.parent.mkdir(parents=True, exist_ok=True)
    preserved = b"preserved diff\n"
    existing.write_bytes(preserved)

    async def fail_diff_refs(*_args: Any, **_kwargs: Any) -> bytes:
        raise AssertionError("diff_refs must not be called on resumed run")

    monkeypatch.setattr(mirror, "diff_refs", fail_diff_refs)
    baseline: dict[str, str] = {}
    resumed = (root / agent_state.DIALOG_FILE).exists()
    result = await agent_job_setup.prepare_review_diff(
        run, repo, base_dir, baseline, resumed=resumed
    )

    assert result == rel
    assert existing.read_bytes() == preserved
    assert (base_dir / rel).read_bytes() == preserved
    assert baseline[rel] == hashlib.sha256(preserved).hexdigest()
    assert (git_dir / "info" / "exclude").read_text(encoding="utf-8").splitlines() == [f"/{rel}"]


@pytest.mark.parametrize("review_diff", ["", "   \n\t "])
def test_build_task_unchanged_without_review_diff(review_diff):
    baseline = build_task("task body", ["a.py"], ["step 1"], "note")
    assert build_task("task body", ["a.py"], ["step 1"], "note", review_diff=review_diff) == baseline


def test_build_task_includes_review_diff_section():
    diff_path = f"{protocol.REVIEW_DIFF_DIR}/j1.diff"
    rendered = build_task("task body", [], review_diff=f"  {diff_path}  ")
    assert REVIEW_DIFF_TITLE in rendered
    assert diff_path in rendered


async def test_agent_worker_review_diff_end_to_end(env, monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )
    captured: dict[str, Any] = {}

    class CaptureLoop(AgentLoop):
        def __init__(self, model, tools, guard, limits, **kwargs) -> None:
            captured["free_reads"] = tools._spec.free_reads
            super().__init__(model, tools, guard, limits, **kwargs)

    monkeypatch.setattr(agent_worker_module, "AgentLoop", CaptureLoop)
    await push_review_refs(env)
    data = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project=PROJECT,
        model=MODEL,
        goal="review change",
        bounds="read diff",
        base_branch=AFTER,
        profile="reviewer",
        compare_ref=BEFORE,
    )
    job_id = data["job"]["id"]
    diff_path = f"{protocol.REVIEW_DIFF_DIR}/{job_id}.diff"
    model = ScriptedChatModel(
        tool_reply("execute", "e1", code=f"print(read({diff_path!r}))"),
        tool_reply("execute", "e2", code="print(diff())"),
        tool_reply("execute", "e3", code="finish('ВЕРДИКТ: принято')"),
    )
    profile = DevlabProfileConfig(
        allow_no_changes=True,
        write_prefixes=[],
        allow_ask_owner=False,
        code_mode=True,
    )
    worker = make_worker(env, model, profiles={"reviewer": profile})

    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    assert diff_path in captured["free_reads"]
    assert diff_path in model.seen[0][1]["content"]
    read_obs = model.seen[1][-1]["content"]
    assert model.seen[1][-1]["role"] == "tool"
    assert "-VALUE = 1" in read_obs
    assert "+VALUE = 2" in read_obs
    diff_obs = model.seen[2][-1]["content"]
    assert model.seen[2][-1]["role"] == "tool"
    assert DIFF_EMPTY in diff_obs
    for branch in (
        f"{protocol.AGENT_BRANCH_PREFIX}{job_id}",
        f"{protocol.WIP_BRANCH_PREFIX}{job_id}",
    ):
        sha = await hub_branch(env, branch)
        if sha is not None:
            assert diff_path not in await tracked_files(env, sha)
