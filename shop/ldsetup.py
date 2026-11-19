"""LaunchDarkly client setup for shop.

Import this module only after the New Relic agent has started. The agent wraps
``ldclient.config.Config`` to add its hook; if the wrap is missing we fail loudly.
"""

from __future__ import annotations

import logging
import os

import ldclient
from ldclient import Context
from ldclient.config import Config
from ldobserve import ObservabilityConfig, ObservabilityPlugin

log = logging.getLogger("shop.ld")

NR_HOOK_NAME = "newrelic-hook"


class AgentHookMissing(RuntimeError):
    pass


def build_config(sdk_key: str, service_name: str, service_version: str, environment: str) -> Config:
    plugin = ObservabilityPlugin(
        ObservabilityConfig(
            service_name=service_name,
            service_version=service_version,
            environment=environment,
        )
    )
    return Config(sdk_key, plugins=[plugin])


def hook_names(config: Config) -> list[str]:
    return [h.metadata.name for h in config.hooks]


def assert_agent_hook(config: Config, *, required: bool) -> None:
    names = hook_names(config)
    log.info("ldclient hooks: %s", names)
    if required and NR_HOOK_NAME not in names:
        raise AgentHookMissing(
            "The New Relic agent did not add its hook to the LaunchDarkly Config. "
            "Start the agent before importing ldclient and set "
            "NEW_RELIC_LAUNCH_DARKLY_ENABLED=true."
        )


def init_ld_client() -> ldclient.LDClient:
    sdk_key = os.environ["LD_SDK_KEY"]
    config = build_config(
        sdk_key,
        service_name=os.environ.get("NEW_RELIC_APP_NAME", "break-the-release-shop"),
        service_version=os.environ.get("SHOP_SERVICE_VERSION", "dev"),
        environment=os.environ.get("LD_ENV_KEY", "production"),
    )
    required = os.environ.get("NEW_RELIC_LAUNCH_DARKLY_ENABLED", "").lower() == "true"
    assert_agent_hook(config, required=required)
    ldclient.set_config(config)
    client = ldclient.get()
    log.info("ldclient initialized=%s", client.is_initialized())
    return client


def build_context(user_key: str, mode: str, request_key: str) -> Context:
    """Build the evaluation context.

    ``user``: a single user context.
    ``multi``: a multi-context of user and request. Milestone 0 tests whether the agent hook
    still records a usable ``feature_flag.context.id`` for this shape.
    """
    user = Context.builder(user_key).kind("user").build()
    if mode == "multi":
        req = Context.builder(request_key).kind("request").build()
        return Context.create_multi(user, req)
    return user
