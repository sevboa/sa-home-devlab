from sa_home_node.plugins import Plugin

from sa_home_devlab.config import (
    DevlabConfig,
    DevlabHubConfig,
    DevlabModelsConfig,
    DevlabNotifyConfig,
)

PLUGIN = Plugin(
    name="devlab",
    config_model=DevlabConfig,
    sections=(
        ("devlab_hub", DevlabHubConfig),
        ("devlab_models", DevlabModelsConfig),
        ("devlab_notify", DevlabNotifyConfig),
    ),
)
