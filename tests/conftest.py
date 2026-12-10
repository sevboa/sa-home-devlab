import pytest

from sa_home_devlab.agent.prompt_texts import use_prompt_texts
from tests.unit.support.agent_fakes import fake_prompt


@pytest.fixture(autouse=True)
def prompt_texts():
    use_prompt_texts(fake_prompt)
    yield
    use_prompt_texts(None)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "Test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@example.com")
