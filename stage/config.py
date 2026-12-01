"""stage configuration. Everything comes from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _metric_keys() -> list[str]:
    return [
        os.environ.get("LD_METRIC_LATENCY", "otel.http.latency"),
        os.environ.get("LD_METRIC_5XX", "otel.http.5XX"),
        os.environ.get("LD_METRIC_ERROR", "otel.http.error"),
    ]


@dataclass(frozen=True)
class Settings:
    redis_url: str = "redis://localhost:6379/0"
    ld_api_token: str = ""
    ld_project_key: str = ""
    ld_env_key: str = ""
    ld_flag_key: str = "checkout-engine"
    ld_api_base: str = "https://app.launchdarkly.com"
    ld_sdk_key: str = ""
    rule_description: str = "Guarded rollout audience"
    metric_keys: list[str] = field(default_factory=_metric_keys)
    console_pin: str = ""
    round_timeout_seconds: float = 600.0
    round_steps: str = "10:30,25:30,50:30"
    result_hold_seconds: float = 12.0
    cooldown_seconds: float = 8.0
    poll_seconds: float = 3.0
    max_users: int = 6000
    slow_ms: int = 300

    @classmethod
    def from_env(cls) -> Settings:
        e = os.environ
        return cls(
            redis_url=e.get("REDIS_URL", "redis://localhost:6379/0"),
            ld_api_token=e.get("LD_API_TOKEN", ""),
            ld_project_key=e.get("LD_PROJECT_KEY", ""),
            ld_env_key=e.get("LD_ENV_KEY", ""),
            ld_flag_key=e.get("LD_FLAG_KEY", "checkout-engine"),
            ld_api_base=e.get("LD_API_BASE", "https://app.launchdarkly.com"),
            ld_sdk_key=e.get("LD_SDK_KEY", ""),
            rule_description=e.get("LD_RULE_DESCRIPTION", "Guarded rollout audience"),
            console_pin=e.get("CONSOLE_PIN", ""),
            round_timeout_seconds=float(e.get("ROUND_TIMEOUT_SECONDS", "600")),
            round_steps=e.get("ROUND_STEPS", "10:30,25:30,50:30"),
            result_hold_seconds=float(e.get("ROUND_RESULT_HOLD_SECONDS", "12")),
            cooldown_seconds=float(e.get("ROUND_COOLDOWN_SECONDS", "8")),
            poll_seconds=float(e.get("ROUND_POLL_SECONDS", "3")),
            max_users=int(e.get("WALL_MAX_USERS", "6000")),
            slow_ms=int(e.get("SHOP_SLOW_MS", "300")),
        )
