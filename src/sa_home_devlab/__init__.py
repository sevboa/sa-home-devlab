from sa_home_node.plugins import Plugin

from sa_home_devlab.config import (
    DevlabConfig,
    DevlabHubConfig,
    DevlabModelsConfig,
    DevlabNotifyConfig,
)
from sa_home_devlab.protocol import (
    CTL_COMMAND_BASE,
    CTL_COMMAND_CONNECT,
    CTL_COMMAND_DRAIN,
    CTL_COMMAND_DROP,
    CTL_COMMAND_FETCH,
    CTL_COMMAND_REVIEWS,
    CTL_COMMAND_SNAPSHOT,
    CTL_COMMAND_WAIT,
    CTL_COMMAND_WATCH,
)

CTL_COMMANDS = (
    CTL_COMMAND_CONNECT,
    CTL_COMMAND_SNAPSHOT,
    CTL_COMMAND_WAIT,
    CTL_COMMAND_WATCH,
    CTL_COMMAND_REVIEWS,
    CTL_COMMAND_DRAIN,
    CTL_COMMAND_BASE,
    CTL_COMMAND_FETCH,
    CTL_COMMAND_DROP,
)

PLUGIN = Plugin(
    name="devlab",
    config_model=DevlabConfig,
    sections=(
        ("devlab_hub", DevlabHubConfig),
        ("devlab_models", DevlabModelsConfig),
        ("devlab_notify", DevlabNotifyConfig),
    ),
    bot="sa_home_devlab.bot.spec:BOT",
)
