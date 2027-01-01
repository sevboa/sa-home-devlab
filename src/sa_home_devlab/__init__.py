from sa_home_node.plugins import Plugin, ServiceSpec

from sa_home_devlab.config import (
    DevlabConfig,
    DevlabHubConfig,
    DevlabModelsConfig,
    DevlabNotifyConfig,
)
from sa_home_devlab.executor.app import run_executor
from sa_home_devlab.hub.app import run_hub
from sa_home_devlab.models.app import run_models


def _socket_of(config: object) -> str:
    return str(getattr(config, "socket", ""))


PLUGIN = Plugin(
    name="devlab",
    config_model=DevlabConfig,
    services=(
        ServiceSpec(
            name="devlab_hub",
            run=run_hub,
            singleton=True,
            process=True,
            endpoint=_socket_of,
            section="devlab_hub",
        ),
        ServiceSpec(
            name="devlab_models",
            run=run_models,
            process=True,
            section="devlab_models",
        ),
        ServiceSpec(
            name="devlab",
            run=run_executor,
            process=True,
            endpoint=_socket_of,
        ),
    ),
    sections=(
        ("devlab_hub", DevlabHubConfig),
        ("devlab_models", DevlabModelsConfig),
        ("devlab_notify", DevlabNotifyConfig),
    ),
    fixups="sa_home_devlab.fixups.devlab:devlab_fixups",
    bot="sa_home_devlab.bot.spec:BOT",
    ctl_commands="sa_home_devlab.ctl:CTL_COMMANDS",
)
