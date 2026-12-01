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
    arm_countdown_seconds: float = 5.0
    cooldown_seconds: float = 8.0
    unreachable_grace_seconds: float = 60.0
    poll_seconds: float = 3.0
    max_users: int = 6000
    slow_ms: int = 300
    public_base_url: str = "https://localhost"
    shop_url: str = "http://shop:8080"
    phone_max_sessions: int = 200
    phone_order_interval: float = 1.5
    phone_active_seconds: float = 30.0
    nr_user_key: str = ""
    nr_account_id: str = ""
    nr_app_name: str = "break-the-release-shop"
    nr_graphql_url: str = "https://api.newrelic.com/graphql"
    nr_panel_window_seconds: int = 30
    nr_panel_interval_seconds: float = 5.0
    recordings_dir: str = "/data/recordings"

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
            arm_countdown_seconds=float(e.get("ROUND_COUNTDOWN_SECONDS", "5")),
            cooldown_seconds=float(e.get("ROUND_COOLDOWN_SECONDS", "8")),
            unreachable_grace_seconds=float(e.get("ROUND_UNREACHABLE_GRACE_SECONDS", "60")),
            poll_seconds=float(e.get("ROUND_POLL_SECONDS", "3")),
            max_users=int(e.get("WALL_MAX_USERS", "6000")),
            slow_ms=int(e.get("SHOP_SLOW_MS", "300")),
            public_base_url=e.get("PUBLIC_BASE_URL", "https://localhost").rstrip("/"),
            shop_url=e.get("SHOP_URL", "http://shop:8080").rstrip("/"),
            phone_max_sessions=int(e.get("PHONE_MAX_SESSIONS", "200")),
            phone_order_interval=float(e.get("PHONE_ORDER_INTERVAL_SECONDS", "1.5")),
            phone_active_seconds=float(e.get("PHONE_ACTIVE_SECONDS", "30")),
            nr_user_key=e.get("NEW_RELIC_USER_KEY", ""),
            nr_account_id=e.get("NEW_RELIC_ACCOUNT_ID", ""),
            nr_app_name=e.get("NEW_RELIC_APP_NAME", "break-the-release-shop"),
            nr_graphql_url=e.get("NEW_RELIC_GRAPHQL_URL", "https://api.newrelic.com/graphql"),
            nr_panel_window_seconds=int(e.get("NR_PANEL_WINDOW_SECONDS", "30")),
            nr_panel_interval_seconds=float(e.get("NR_PANEL_INTERVAL_SECONDS", "5")),
            recordings_dir=e.get("RECORDINGS_DIR", "/data/recordings"),
        )
