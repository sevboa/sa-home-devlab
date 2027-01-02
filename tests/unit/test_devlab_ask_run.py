from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.agent.model import ModelError, ModelReply
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.worker import TestWorker, WorkerSettings
from sa_home_devlab.wire import Job
from tests.unit.support.fakes import FakeTestRunner

JOB_ID = "askjob1"
PROJECT = "demo"
CLIENT = "laptop"
MODEL = "test-model"
TEMPLATE = "Одним предложением: { topic } в тоне { tone }."
FIELDS = {"topic": "рой нод", "tone": "кратко"}
PROMPT = "Одним предложением: рой нод в тоне кратко."
ANSWER = "Рой нод — это несколько нод с общей оболочкой бота."
GATEWAY_ERROR_TEXT = "шлюз недоступен: ClientConnectionError"
HUB_URL = "http://hub:8080"
EXECUTOR_TOKEN = "dlh_test_token"


def ask_job(prompt: str = PROMPT, fields: dict[str, str] | None = None) -> Job:
    return Job(
        id=JOB_ID,
        kind=protocol.JOB_KIND_ASK,
        project=PROJECT,
        client=CLIENT,
        model=MODEL,
        task=prompt,
        base_branch="",
        priority=0,
        status=protocol.STATUS_QUEUED,
        executor=None,
        created="2026-12-21T00:00:00",
        started=None,
        finished=None,
        tokens=0,
        cost_usd=0.0,
        params={"fields": dict(FIELDS if fields is None else fields)},
    )


class FakeChat:
    def __init__(self, models: FakeModels, model: str, job_id: str) -> None:
        self._models = models
        self.model = model
        self.job_id = job_id

    async def complete(
        self, messages: list[dict], tools: list[dict], *, extra: dict | None = None
    ) -> ModelReply:
        self._models.seen.append((self.model, self.job_id, list(messages)))
        self._models.extras.append(extra)
        if self._models.error is not None:
            raise self._models.error
        return ModelReply(content=ANSWER)


class FakeModels:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.seen: list[tuple[str, str, list[dict]]] = []
        self.extras: list[dict | None] = []

    def __call__(self, model: str, job_id: str, **kwargs: object) -> FakeChat:
        return FakeChat(self, model, job_id)

    @property
    def prompts(self) -> list[str]:
        return [
            "\n".join(str(message.get("content", "")) for message in messages)
            for _model, _job_id, messages in self.seen
        ]


class FakeAskRunner:
    def __init__(self, answer: str = ANSWER, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[tuple[Job, dict]] = []

    async def complete(self, job: Job, fields: dict) -> str:
        self.calls.append((job, fields))
        if self.error is not None:
            raise self.error
        return self.answer


@pytest.fixture
def settings(tmp_path) -> WorkerSettings:
    return WorkerSettings(
        hub_url=HUB_URL,
        token=EXECUTOR_TOKEN,
        work_dir=tmp_path / "work",
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
    )


@pytest.fixture
def hub() -> ExecutorHub:
    return ExecutorHub(HUB_URL, EXECUTOR_TOKEN)


@pytest.fixture
def runner() -> FakeTestRunner:
    return FakeTestRunner()


def ask_worker(hub: ExecutorHub, settings: WorkerSettings, runner, ask: object) -> TestWorker:
    return TestWorker(hub, runner, settings, ask_runner=ask)


def claim_and_post(hub: ExecutorHub, worker: TestWorker, job: Job):
    with (
        patch.object(hub, "claim", new_callable=AsyncMock) as claim,
        patch.object(hub, "post", new_callable=AsyncMock) as post,
    ):
        claim.return_value = job
        post.return_value = protocol.MSG_DONE
        claimed = asyncio.run(worker.claim_once())
    return claimed, claim, post


def ask_runner(models: object):
    from sa_home_devlab.executor.ask import AskRunner

    return AskRunner(models)


def test_ask_runner_answers_with_one_completion():
    models = FakeModels()

    async def run_test() -> str:
        return await ask_runner(models).complete(ask_job(TEMPLATE), dict(FIELDS))

    assert asyncio.run(run_test()) == ANSWER
    assert len(models.seen) == 1


def test_ask_runner_sends_the_job_model_and_the_filled_prompt():
    models = FakeModels()

    async def run_test() -> None:
        await ask_runner(models).complete(ask_job(TEMPLATE), dict(FIELDS))

    asyncio.run(run_test())
    assert models.seen[0][:2] == (MODEL, JOB_ID)
    assert PROMPT in models.prompts[0]


def test_ask_runner_keeps_braces_of_a_ready_prompt_without_fields():
    models = FakeModels()
    ready_prompt = "Объясни код: def answer(): return {value}"

    async def run_test() -> None:
        await ask_runner(models).complete(ask_job(ready_prompt, fields={}), {})

    asyncio.run(run_test())
    assert models.prompts[0] == ready_prompt


def test_ask_runner_passes_the_request_params_of_the_job():
    models = FakeModels()
    job = ask_job(PROMPT, fields={})
    job.params[protocol.PARAM_REQUEST] = {"reasoning": {"max_tokens": 1500}}
    asyncio.run(ask_runner(models).complete(job, {}))
    assert models.extras == [{"reasoning": {"max_tokens": 1500}}]


def test_stop_interrupts_the_running_ask(hub, settings, runner):
    class HangingAskRunner:
        def __init__(self) -> None:
            self.started = asyncio.Event()
            self.interrupted = False

        async def complete(self, job: Job, fields: dict) -> str:
            self.started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.interrupted = True
                raise
            return ANSWER

    async def run_test() -> tuple[bool, list[str]]:
        ask = HangingAskRunner()
        worker = ask_worker(hub, settings, runner, ask)
        with (
            patch.object(hub, "claim", AsyncMock(return_value=ask_job())),
            patch.object(hub, "post", AsyncMock(return_value=protocol.MSG_STOPPED)) as post,
            patch.object(hub, "poll", AsyncMock(return_value=([stop], 1))),
        ):
            claiming = asyncio.create_task(worker.claim_once())
            await ask.started.wait()
            await worker.poll_once()
            await asyncio.wait_for(claiming, 5)
        return ask.interrupted, [call.args[1] for call in post.call_args_list]

    stop = MagicMock(kind=protocol.MSG_STOP, job_id=JOB_ID)
    assert asyncio.run(run_test()) == (True, [protocol.MSG_STOPPED])


def test_ask_runner_reports_the_gateway_error():
    models = FakeModels(error=ModelError(GATEWAY_ERROR_TEXT))

    async def run_test() -> None:
        with pytest.raises(ModelError):
            await ask_runner(models).complete(ask_job(TEMPLATE), dict(FIELDS))

    asyncio.run(run_test())


def test_claim_once_claims_test_and_ask_jobs(hub, settings, runner):
    worker = ask_worker(hub, settings, runner, FakeAskRunner())
    claimed, claim, _post = claim_and_post(hub, worker, ask_job())
    assert claimed is True
    assert set(claim.call_args.args[0]) == {protocol.JOB_KIND_TEST, protocol.JOB_KIND_ASK}


def test_ask_answer_reaches_the_hub_in_the_done_payload(hub, settings, runner):
    ask = FakeAskRunner()
    job = ask_job()
    worker = ask_worker(hub, settings, runner, ask)
    _claimed, _claim, post = claim_and_post(hub, worker, job)
    assert post.call_args.args[1] == protocol.MSG_DONE
    assert post.call_args.args[2][protocol.PAYLOAD_TEXT] == ANSWER
    assert ask.calls[0] == (job, FIELDS)


def test_gateway_error_fails_the_ask_job(hub, settings, runner):
    ask = FakeAskRunner(error=ModelError(GATEWAY_ERROR_TEXT))
    worker = ask_worker(hub, settings, runner, ask)
    _claimed, _claim, post = claim_and_post(hub, worker, ask_job())
    assert post.call_args.args[1] == protocol.MSG_FAILED
    assert GATEWAY_ERROR_TEXT in post.call_args.args[2][protocol.PAYLOAD_TEXT]


def test_ask_job_needs_no_sandbox(hub, settings, runner):
    worker = ask_worker(hub, settings, runner, FakeAskRunner())
    job = ask_job()
    with (
        patch.object(hub, "claim", new_callable=AsyncMock) as claim,
        patch.object(hub, "post", new_callable=AsyncMock) as post,
    ):
        claim.return_value = job
        post.return_value = protocol.MSG_DONE
        asyncio.run(worker.claim_once())
    assert runner.requests == []


def test_ask_job_builds_no_mirror(hub, settings, runner):
    worker = ask_worker(hub, settings, runner, FakeAskRunner())
    job = ask_job()
    mirror = MagicMock()
    with (
        patch.object(hub, "claim", new_callable=AsyncMock) as claim,
        patch.object(hub, "post", new_callable=AsyncMock) as post,
        patch("sa_home_devlab.executor.worker.ProjectMirror", mirror),
    ):
        claim.return_value = job
        post.return_value = protocol.MSG_DONE
        asyncio.run(worker.claim_once())
    mirror.assert_not_called()
