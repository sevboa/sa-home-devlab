from __future__ import annotations

from pathlib import PurePosixPath

from sa_home_devlab import protocol

TESTS_DIR = "tests"


def in_tests_dir(path: str) -> bool:
    return TESTS_DIR in PurePosixPath(path).parts[:-1] and not path.startswith(protocol.RESOURCE_DIR)
