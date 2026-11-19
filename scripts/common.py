"""Shared helpers for scripts: env loading, logging, LaunchDarkly client construction."""

from __future__ import annotations

import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from shop.logging_setup import configure_logging  # noqa: E402
from stage.ld_api import LDApi  # noqa: E402

RULE_DESCRIPTION = "Guarded rollout audience"


def require_env(*names: str) -> dict[str, str]:
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        sys.stderr.write(f"missing environment variables: {', '.join(missing)}\n")
        sys.stderr.write("copy .env.example to .env and fill it in, then run through make\n")
        sys.exit(2)
    return {n: os.environ[n] for n in names}


def ld_from_env() -> LDApi:
    env = require_env("LD_API_TOKEN", "LD_PROJECT_KEY", "LD_ENV_KEY")
    return LDApi(
        env["LD_API_TOKEN"],
        env["LD_PROJECT_KEY"],
        env["LD_ENV_KEY"],
        base_url=os.environ.get("LD_API_BASE", "https://app.launchdarkly.com"),
    )


def metric_keys() -> list[str]:
    return [
        os.environ.get("LD_METRIC_LATENCY", "otel.http.latency"),
        os.environ.get("LD_METRIC_5XX", "otel.http.5XX"),
        os.environ.get("LD_METRIC_ERROR", "otel.http.error"),
    ]


def setup_logging() -> logging.Logger:
    configure_logging(os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("httpx").setLevel(logging.WARNING)
    return logging.getLogger("scripts")
