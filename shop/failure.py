"""Failure mode for the new code path. Lives in Redis, never in a flag (CLAUDE.md rule 2)."""

from __future__ import annotations

import json
import logging
import random
import time
from dataclasses import dataclass

import redis

log = logging.getLogger("shop.failure")

FAILURE_KEY = "failure:mode"
KINDS = ("none", "latency", "5xx", "error")

# Default calibration per severity. Milestone 0 tunes these.
LATENCY_MS = {1: 250, 2: 600, 3: 1500}
BAD_RATE = {1: 0.10, 2: 0.30, 3: 0.70}


class CheckoutFailed(RuntimeError):
    """Raised by the 'error' failure mode inside the request handler."""


@dataclass(frozen=True)
class FailureMode:
    kind: str = "none"
    severity: int = 0
    latency_ms: int | None = None
    rate: float | None = None

    @property
    def effective_latency_ms(self) -> int:
        if self.latency_ms is not None:
            return self.latency_ms
        return LATENCY_MS.get(self.severity, 0)

    @property
    def effective_rate(self) -> float:
        if self.rate is not None:
            return self.rate
        return BAD_RATE.get(self.severity, 0.0)

    def to_json(self) -> str:
        return json.dumps(
            {
                "kind": self.kind,
                "severity": self.severity,
                "latency_ms": self.latency_ms,
                "rate": self.rate,
            }
        )

    @classmethod
    def from_json(cls, raw: str | bytes | None) -> FailureMode:
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            return cls()
        kind = data.get("kind", "none")
        if kind not in KINDS:
            kind = "none"
        return cls(
            kind=kind,
            severity=int(data.get("severity") or 0),
            latency_ms=data.get("latency_ms"),
            rate=data.get("rate"),
        )


class FailureModeReader:
    """Reads the failure mode from Redis with a short in-process cache."""

    def __init__(self, client: redis.Redis, ttl_seconds: float = 0.5) -> None:
        self._client = client
        self._ttl = ttl_seconds
        self._cached = FailureMode()
        self._cached_at = 0.0
        self._warned = False

    def read(self) -> FailureMode:
        now = time.monotonic()
        if now - self._cached_at < self._ttl:
            return self._cached
        try:
            self._cached = FailureMode.from_json(self._client.get(FAILURE_KEY))
            self._warned = False
        except redis.RedisError as exc:
            if not self._warned:
                log.warning("redis unavailable, failure mode defaults to none: %s", exc)
                self._warned = True
            self._cached = FailureMode()
        self._cached_at = now
        return self._cached


def set_failure_mode(client: redis.Redis, mode: FailureMode) -> None:
    client.set(FAILURE_KEY, mode.to_json())


def clear_failure_mode(client: redis.Redis) -> None:
    client.delete(FAILURE_KEY)


def apply_failure(mode: FailureMode, rng: random.Random | None = None) -> int:
    """Apply the failure mode to a v2 request. Returns the HTTP status to send.

    latency: sleep, then 200.
    5xx: return 500 for a fraction of requests, without raising.
    error: raise CheckoutFailed for a fraction of requests.
    """
    rng = rng or random
    if mode.kind == "latency":
        time.sleep(mode.effective_latency_ms / 1000.0)
        return 200
    if mode.kind == "5xx":
        return 500 if rng.random() < mode.effective_rate else 200
    if mode.kind == "error":
        if rng.random() < mode.effective_rate:
            raise CheckoutFailed(f"checkout engine v2 failed (severity {mode.severity})")
        return 200
    return 200
