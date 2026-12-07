from __future__ import annotations

from sa_home_devlab.config import DevlabConfig
from sa_home_devlab.executor.podman import PodmanTestRunner


def build_runner(cfg: DevlabConfig) -> PodmanTestRunner:
    return PodmanTestRunner(cfg)
