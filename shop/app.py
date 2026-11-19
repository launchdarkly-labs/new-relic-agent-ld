"""Checkout service under release.

Rule 1 in CLAUDE.md: the New Relic agent starts before anything imports ldclient.
Under ``newrelic-admin run-program`` the call below is a no-op; otherwise it starts the agent.
"""

from __future__ import annotations

import os

import newrelic.agent

newrelic.agent.initialize(
    os.environ.get("NEW_RELIC_CONFIG_FILE"), os.environ.get("NEW_RELIC_ENVIRONMENT")
)

# ruff: noqa: E402
import json
import logging
import random
import time
import uuid
from typing import Any

import redis
from flask import Flask, Response, jsonify, request

from shop.failure import CheckoutFailed, FailureMode, FailureModeReader, apply_failure
from shop.ldsetup import build_context, init_ld_client
from shop.logging_setup import configure_logging, log_event

configure_logging(os.environ.get("SHOP_LOG_LEVEL", "INFO"))
log = logging.getLogger("shop")

FLAG_KEY = os.environ.get("LD_FLAG_KEY", "checkout-engine")
CONTEXT_MODE = os.environ.get("SHOP_CONTEXT_MODE", "user")
SLOW_MS = int(os.environ.get("SHOP_SLOW_MS", "300"))
EVENTS_CHANNEL = "shop:events"
BASE_LATENCY_MS = (20.0, 6.0)  # mean, stddev for the healthy path

app = Flask(__name__)
redis_client: redis.Redis = redis.Redis.from_url(
    os.environ.get("REDIS_URL", "redis://localhost:6379/0"),
    socket_timeout=0.5,
    socket_connect_timeout=0.5,
)
failure_reader = FailureModeReader(redis_client)
if os.environ.get("SHOP_EXPORT_STATS", "").lower() == "true":
    from shop import export_stats

    export_stats.install()
ld_client = init_ld_client()
_publish_warned = False


def healthy_work() -> None:
    time.sleep(max(0.0, random.gauss(*BASE_LATENCY_MS)) / 1000.0)


def publish_event(event: dict[str, Any]) -> None:
    global _publish_warned
    try:
        redis_client.publish(EVENTS_CHANNEL, json.dumps(event, separators=(",", ":")))
        _publish_warned = False
    except redis.RedisError as exc:
        if not _publish_warned:
            log.warning("event publish failed: %s", exc)
            _publish_warned = True


def outcome_for(status: int, duration_ms: float) -> str:
    if status >= 500:
        return "error"
    if duration_ms >= SLOW_MS:
        return "slow"
    return "ok"


@app.get("/healthz")
def healthz() -> Response:
    # No flag evaluation here.
    return jsonify({"ok": True})


@app.post("/api/checkout")
def checkout() -> tuple[Response, int]:
    body = request.get_json(silent=True) or {}
    user_key = str(body.get("user") or f"anon-{uuid.uuid4().hex[:8]}")[:64]
    is_phone = bool(body.get("phone", False))
    request_key = uuid.uuid4().hex
    started = time.perf_counter()

    # Exactly one flag evaluation per transaction (CLAUDE.md rule 2).
    context = build_context(user_key, CONTEXT_MODE, request_key)
    variation = ld_client.variation(FLAG_KEY, context, "v1")

    mode: FailureMode = failure_reader.read()
    status = 200
    try:
        healthy_work()
        if variation == "v2":
            status = apply_failure(mode)
    except CheckoutFailed:
        duration_ms = (time.perf_counter() - started) * 1000
        publish_event(_event(user_key, variation, 500, duration_ms, is_phone, mode))
        raise

    duration_ms = (time.perf_counter() - started) * 1000
    publish_event(_event(user_key, variation, status, duration_ms, is_phone, mode))
    return (
        jsonify(
            {
                "order_id": request_key[:12],
                "variation": variation,
                "status": status,
                "duration_ms": round(duration_ms, 1),
            }
        ),
        status,
    )


def _event(
    user_key: str,
    variation: str,
    status: int,
    duration_ms: float,
    is_phone: bool,
    mode: FailureMode,
) -> dict[str, Any]:
    return {
        "t": int(time.time() * 1000),
        "u": user_key,
        "v": variation,
        "s": status,
        "d": round(duration_ms, 1),
        "p": is_phone,
        "o": outcome_for(status, duration_ms),
        "f": mode.kind if variation == "v2" else "none",
    }


log_event(log, "shop ready", flag=FLAG_KEY, context_mode=CONTEXT_MODE, slow_ms=SLOW_MS)
