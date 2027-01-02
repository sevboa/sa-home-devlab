from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

CPUSET_PATTERN = r"^[0-9]+(-[0-9]+)?(,[0-9]+(-[0-9]+)?)*$"
OPTIONAL_CPUSET_PATTERN = r"^(|" + CPUSET_PATTERN[1:-1] + ")$"
EXTERNAL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
EXECUTOR_DIR = "executor"
PROXY_DIR_NAME = "proxy"
PROXY_SOCKET_NAME = "external.sock"

LLAMACPP_DEFAULTS: dict[str, Any] = {
    "free": True,
    "remote": False,
    "threads": 8,
    "threads_night": 12,
    "cpus": "0-5,12-17",
}


class DevlabProfileConfig(BaseModel):
    prompt_file: str = ""
    intro_file: str = ""
    reminder_file: str = ""
    max_steps: int | None = Field(default=None, ge=1)
    max_wall_s: float | None = Field(default=None, gt=0)
    max_tokens: int | None = Field(default=None, ge=1)
    write_prefixes: list[str] = Field(default_factory=list)
    allow_no_changes: bool = False
    allow_ask_owner: bool = True
    expect_red: bool = False
    write_new_only: bool = False
    plan_check: bool = False
    draft_after_reads: int = Field(default=0, ge=0)
    require_verdict: bool = False
    required_text: list[str] = Field(default_factory=list)
    code_mode: bool = False
    prompt_lang: Literal["ru", "en"] = "ru"
    prompt_style: Literal["cb_v1", "cb_v2", "cb_v3", "cb_v4", "cb_v5"] = "cb_v3"
    remote_style: Literal["r1", "r2", "r3"] = "r3"
    protocol: Literal["tool", "text"] | None = None
    call_adapter: Literal["tool", "text", "text_bracket"] | None = None
    quick_steps: int = Field(default=0, ge=0)
    quick_params: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)


class DevlabExternalDefaultsConfig(BaseModel):
    quota_poll_s: int = Field(default=300, ge=1)
    quota_min_5h: float = Field(default=0.20, ge=0.0, le=1.0)
    quota_min_weekly: float = Field(default=0.15, ge=0.0, le=1.0)
    max_daily_weekly_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    max_job_weekly_pct: float = Field(default=10.0, ge=0.0, le=100.0)
    proxy_allow_hosts: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_proxy_hosts(self) -> DevlabExternalDefaultsConfig:
        for host in self.proxy_allow_hosts:
            if "*" in host or not host.strip():
                raise ValueError(f"недопустимый хост в proxy_allow_hosts: {host!r}")
        return self


class DevlabExternalConfig(BaseModel):
    driver: str = ""
    enabled: bool = True
    image: str = ""
    default_model: str = ""
    quota_group: str = ""
    profiles: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _enabled_requires_fields(self) -> DevlabExternalConfig:
        if self.enabled:
            missing = [
                name
                for name in ("driver", "image", "default_model")
                if not getattr(self, name).strip()
            ]
            if missing:
                raise ValueError(
                    f"включённый внешний логин требует непустые поля: {', '.join(missing)}"
                )
        if self.image and not EXTERNAL_NAME_RE.fullmatch(self.image):
            raise ValueError(f"недопустимый тег образа: {self.image!r}")
        return self

    def model_for_profile(self, profile: str) -> str:
        return self.profiles.get(profile) or self.default_model


class DevlabConfig(BaseModel):
    socket: str = "./data/devlab.sock"
    root: str = "/models/sa-home/devlab"
    user: str = "devlab"
    hub_url: str = ""
    hub_token: str = ""
    work_dir: str = ""
    poll_interval_s: float = Field(default=5.0, gt=0)
    heartbeat_interval_s: float = Field(default=30.0, gt=0)
    owner_wait_s: float = Field(default=3600.0, ge=0)
    freeze_max_s: float = Field(default=300.0, gt=0)
    neighbor_socket: str = ""
    switch_url: str = ""
    test_image: str = "docker.io/library/python:3.13-slim"
    test_cpuset: str = Field(default="6-11,18-23", pattern=CPUSET_PATTERN)
    test_cpus: float = Field(default=12.0, gt=0)
    test_memory: str = Field(default="24g", pattern=r"^[0-9]+[kmg]$")
    agent_cpuset: str = Field(default="6-11", pattern=CPUSET_PATTERN)
    agent_cpus: float = Field(default=6.0, gt=0)
    agent_memory: str = Field(default="12g", pattern=r"^[0-9]+[kmg]$")
    agent_slots: int = Field(default=1, ge=1, le=4)
    agent_slot_models: list[Literal["any", "local", "remote", "external"]] = Field(
        default_factory=list, max_length=4
    )
    build_timeout_s: float = Field(default=1800.0, gt=0)
    agent_max_steps: int = Field(default=60, ge=1)
    agent_max_wall_s: float = Field(default=8 * 3600.0, gt=0)
    agent_max_red_runs: int = Field(default=5, ge=1)
    agent_max_cost_usd: float = Field(default=2.0, ge=0)
    agent_max_tokens: int = Field(default=0, ge=0)
    agent_context_tokens: int = Field(default=16000, ge=1000)
    agent_reply_tokens: int = Field(default=2000, ge=100)
    agent_finish_nudge_after: int = Field(default=3, ge=0)
    agent_reply_cap_tokens: int = Field(default=16384, ge=1)
    agent_profiles: dict[str, DevlabProfileConfig] = Field(default_factory=dict)
    specs_dir: str = ""
    external_defaults: DevlabExternalDefaultsConfig = Field(
        default_factory=DevlabExternalDefaultsConfig
    )
    external: dict[str, DevlabExternalConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_external_logins(self) -> DevlabConfig:
        for login in self.external:
            if not EXTERNAL_NAME_RE.fullmatch(login):
                raise ValueError(f"недопустимое имя внешнего логина: {login!r}")
        return self


def executor_work_dir(cfg: DevlabConfig) -> Path:
    return Path(cfg.work_dir) if cfg.work_dir else Path(cfg.root) / EXECUTOR_DIR


def proxy_dir_of(cfg: DevlabConfig) -> Path:
    return executor_work_dir(cfg) / PROXY_DIR_NAME


def proxy_socket_of(cfg: DevlabConfig) -> Path:
    return proxy_dir_of(cfg) / PROXY_SOCKET_NAME


class DevlabAdvisorConfig(BaseModel):
    model: str = ""
    projects: list[str] = Field(default_factory=list)
    prompt_file: str = ""
    wait_s: float = Field(default=45.0, gt=0, le=55)
    request_params: dict[str, Any] = Field(default_factory=dict)


class DevlabHubConfig(BaseModel):
    socket: str = "./data/devlab_hub.sock"
    port: int = Field(default=8720, ge=1, le=65535)
    data_dir: Path = Path("/mnt/data/devlab")
    bind_host: str = ""
    address_command: list[str] = Field(default_factory=list)
    mailbox_retention_days: int = Field(default=30, ge=1)
    stalled_after_min: int = Field(default=45, ge=1)
    stall_check_s: float = Field(default=60.0, gt=0)
    executor_node: str = ""
    hub_node: str = ""
    content_dir: str = ""
    all_jobs_clients: list[str] = Field(default_factory=list)
    upstreams: dict[str, str] = Field(default_factory=dict)
    tools_lang: Literal["en", "ru"] = "en"
    bench_windows: list[str] = Field(default_factory=list)
    webui_url: str = ""
    webui_token: str = ""
    webui_model: str = ""
    architect_model: str = ""
    advisor: DevlabAdvisorConfig = Field(default_factory=DevlabAdvisorConfig)
    backup_dir: Path | None = None
    backup_interval_s: float = Field(default=3600.0, ge=0)
    backup_keep: int = Field(default=48, ge=1)


class DevlabNotifyConfig(BaseModel):
    enabled: bool = False
    poll_s: float = Field(default=30.0, gt=0)
    facts_max_chars: int = Field(default=1500, ge=100)


class DevlabModelConfig(BaseModel):
    kind: Literal["openai", "llamacpp"] = "openai"
    base_url: str = ""
    model: str = ""
    api_key: str = ""
    proxy: str = ""
    free: bool = False
    price_in_per_m: float = Field(default=0.0, ge=0)
    price_out_per_m: float = Field(default=0.0, ge=0)
    rpm: int = Field(default=0, ge=0)
    rpd: int = Field(default=0, ge=0)
    context: int = Field(default=0, ge=0)
    remote: bool = True
    report_cost: bool = False
    params: dict[str, Any] = Field(default_factory=dict)
    override: dict[str, Any] = Field(default_factory=dict)
    read_timeout_s: int = Field(default=300, ge=1)
    gguf: str = ""
    threads: int = Field(default=0, ge=0)
    threads_night: int = Field(default=0, ge=0)
    cpus: str = Field(default="", pattern=OPTIONAL_CPUSET_PATTERN)
    cpus_night: str = Field(default="", pattern=OPTIONAL_CPUSET_PATTERN)
    idle_unload_s: int = Field(default=600, ge=0)
    extra_args: list[str] = Field(default_factory=list)
    shared_key: bool = False
    provider_quota: bool = False
    keep_reasoning: int | None = Field(default=None, ge=0)
    prompt_set: str = Field(default="plain", pattern=r"^[a-z0-9][a-z0-9_-]*$")
    family: str = Field(default="", pattern=r"^([a-z0-9][a-z0-9_-]*)?$")
    include_setting: bool = False
    use_prompt_style: bool = False
    call_adapter: Literal["tool", "text", "text_bracket"] = "tool"

    @model_validator(mode="before")
    @classmethod
    def _local_defaults(cls, data: Any) -> Any:
        if isinstance(data, dict) and data.get("kind") == "llamacpp":
            return {**LLAMACPP_DEFAULTS, **data}
        return data

    @model_validator(mode="after")
    def _llamacpp_needs_gguf(self) -> DevlabModelConfig:
        if self.kind == "llamacpp" and not self.gguf:
            raise ValueError("kind=llamacpp требует gguf")
        return self


class DevlabModelsConfig(BaseModel):
    hub_url: str = ""
    hub_token: str = ""
    port: int = Field(default=8721, ge=1, le=65535)
    bind_host: str = ""
    address_command: list[str] = Field(default_factory=list)
    data_dir: Path = Path("./data/devlab_models")
    llamacpp_bin: str = "llama-server"
    llamacpp_port_min: int = Field(default=8730, ge=1, le=65535)
    llamacpp_port_max: int = Field(default=8749, ge=1, le=65535)
    freeze_max_s: float = Field(default=300.0, gt=0)
    neighbor_socket: str = ""
    entries: dict[str, DevlabModelConfig] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _collect_entries(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        own = {k: v for k, v in data.items() if k in cls.model_fields}
        own["entries"] = {k: v for k, v in data.items() if k not in cls.model_fields and isinstance(v, dict)}
        return own
