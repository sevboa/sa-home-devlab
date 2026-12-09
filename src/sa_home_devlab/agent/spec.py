from __future__ import annotations

from dataclasses import dataclass

DEFAULT_COMMAND_TIMEOUT_S = 120.0
DEFAULT_TEST_TIMEOUT_S = 3600.0
DEFAULT_NARROW_TEST_TIMEOUT_S = 120.0
DEFAULT_OUTPUT_CHARS = 6000
SCRIPT_TIMEOUT_EXTRA_S = 30.0


@dataclass(frozen=True)
class AgentSpec:
    test_argv: tuple[str, ...] = ()
    checks: tuple[tuple[str, ...], ...] = ()
    allowed_commands: tuple[str, ...] = ()
    forbidden_paths: tuple[str, ...] = ()
    secret_paths: tuple[str, ...] = ()
    locked_paths: tuple[str, ...] = ()
    skip_tests: tuple[str, ...] = ()
    diff_prefixes: tuple[str, ...] = ()
    write_prefixes: tuple[str, ...] = ()
    allow_no_changes: bool = False
    scoped_tests: bool = False
    expect_red: bool = False
    write_new_only: bool = False
    plan_check: bool = False
    draft_after_reads: int = 0
    free_reads: int = 0
    draft_path: str = ""
    require_verdict: bool = False
    code_mode: bool = False
    prompt_lang: str = "ru"
    prompt_style: str = "cb_v3"
    remote_style: str = ""
    command_timeout_s: float = DEFAULT_COMMAND_TIMEOUT_S
    test_timeout_s: float = DEFAULT_TEST_TIMEOUT_S
    narrow_test_timeout_s: float = DEFAULT_NARROW_TEST_TIMEOUT_S
    output_chars: int = DEFAULT_OUTPUT_CHARS

    @property
    def script_timeout_s(self) -> float:
        return self.command_timeout_s + self.narrow_test_timeout_s + SCRIPT_TIMEOUT_EXTRA_S
