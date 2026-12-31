from __future__ import annotations

import pytest
from pydantic import ValidationError

from sa_home_devlab import protocol
from sa_home_devlab.config import (
    DevlabConfig,
    DevlabExternalConfig,
    DevlabExternalDefaultsConfig,
)


def test_agent_slot_models_accepts_external():
    cfg = DevlabConfig(agent_slot_models=["local", "remote", "external"])
    assert cfg.agent_slot_models == ["local", "remote", "external"]


def test_external_defaults_proxy_allow_hosts_empty_by_default():
    cfg = DevlabExternalDefaultsConfig()
    assert cfg.proxy_allow_hosts == []


@pytest.mark.parametrize("bad_host", ["*", "*.example.com", "api.*.example.com", "   ", ""])
def test_external_defaults_rejects_wildcard_or_empty_proxy_host(bad_host):
    with pytest.raises(ValidationError):
        DevlabExternalDefaultsConfig(proxy_allow_hosts=[bad_host])


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("quota_min_5h", -0.01),
        ("quota_min_5h", 1.01),
        ("quota_min_weekly", -0.1),
        ("quota_min_weekly", 1.5),
        ("max_daily_weekly_pct", -1.0),
        ("max_daily_weekly_pct", 100.1),
        ("max_job_weekly_pct", -0.5),
        ("max_job_weekly_pct", 150.0),
    ],
)
def test_external_defaults_validates_percentages(field, value):
    with pytest.raises(ValidationError):
        DevlabExternalDefaultsConfig(**{field: value})


def test_external_defaults_accepts_boundary_percentages():
    cfg = DevlabExternalDefaultsConfig(
        quota_min_5h=0.0,
        quota_min_weekly=1.0,
        max_daily_weekly_pct=0.0,
        max_job_weekly_pct=100.0,
    )
    assert cfg.quota_min_5h == 0.0
    assert cfg.quota_min_weekly == 1.0
    assert cfg.max_daily_weekly_pct == 0.0
    assert cfg.max_job_weekly_pct == 100.0


@pytest.mark.parametrize("missing", ["driver", "image", "default_model"])
def test_enabled_external_requires_non_empty_fields(missing):
    data = {
        "driver": "cli",
        "enabled": True,
        "image": "ext-cli",
        "default_model": "model-small",
    }
    data[missing] = "   "
    with pytest.raises(ValidationError):
        DevlabExternalConfig(**data)


@pytest.mark.parametrize("bad_name", ["", "-bad", "Bad", "a/b", "devlab/ext-cli:1.0", "ext-cli\n"])
def test_external_rejects_bad_login_or_image_tag(bad_name):
    with pytest.raises(ValidationError):
        DevlabExternalConfig(driver="cli", enabled=True, image=bad_name, default_model="model-small")
    with pytest.raises(ValidationError):
        DevlabConfig(
            external={
                bad_name: DevlabExternalConfig(
                    driver="cli", enabled=True, image="ext-cli", default_model="model-small"
                )
            }
        )


def test_disabled_external_allows_empty_fields():
    cfg = DevlabExternalConfig(driver="cli", enabled=False)
    assert cfg.enabled is False


def test_model_for_profile_uses_override_or_default():
    cfg = DevlabExternalConfig(
        driver="cli",
        enabled=True,
        image="ext-cli",
        default_model="model-small",
        profiles={"tester": "model-large"},
    )
    assert cfg.model_for_profile("tester") == "model-large"
    assert cfg.model_for_profile("executor") == "model-small"


def test_protocol_external_constants():
    assert protocol.MODEL_KIND_EXTERNAL == "external"
    limit_fields = {
        protocol.LIMIT_QUOTA_OK,
        protocol.LIMIT_REASON,
        protocol.LIMIT_BUCKETS,
        protocol.LIMIT_DAILY_SPENT_PCT,
        protocol.LIMIT_DAILY_LIMIT_PCT,
        protocol.LIMIT_DAILY_UNLOCKED,
    }
    assert len(limit_fields) == 6
    assert all(isinstance(name, str) and name for name in limit_fields)
    assert protocol.ACTION_QUOTA_UNLOCK == "quota_unlock"
    assert protocol.FIELD_QUOTA_UNLOCKED == "quota_unlocked"
    assert protocol.FIELD_DAY == "day"
