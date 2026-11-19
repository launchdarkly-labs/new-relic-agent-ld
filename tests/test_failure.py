import random

import pytest

from shop.failure import CheckoutFailed, FailureMode, apply_failure


def test_from_json_defaults_on_garbage():
    assert FailureMode.from_json(None).kind == "none"
    assert FailureMode.from_json(b"not json").kind == "none"
    assert FailureMode.from_json('{"kind":"bogus"}').kind == "none"


def test_roundtrip():
    m = FailureMode(kind="latency", severity=3, latency_ms=50)
    back = FailureMode.from_json(m.to_json())
    assert back == m
    assert back.effective_latency_ms == 50


def test_5xx_rate_uses_severity_table():
    m = FailureMode(kind="5xx", severity=3)
    rng = random.Random(1)
    statuses = [apply_failure(m, rng) for _ in range(500)]
    frac = statuses.count(500) / len(statuses)
    assert 0.6 < frac < 0.8


def test_error_raises():
    m = FailureMode(kind="error", severity=1, rate=1.0)
    with pytest.raises(CheckoutFailed):
        apply_failure(m)


def test_none_is_200():
    assert apply_failure(FailureMode()) == 200
