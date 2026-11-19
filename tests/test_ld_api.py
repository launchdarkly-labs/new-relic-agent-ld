import httpx
import pytest

from stage.ld_api import LDApi, LDApiError, kind_clause, percent_steps


def make_api(handler):
    api = LDApi("tok", "proj", "prod")
    api._client = httpx.Client(
        base_url="https://app.launchdarkly.com",
        headers={"Authorization": "tok", "Content-Type": "application/json"},
        transport=httpx.MockTransport(handler),
    )
    return api


def test_percent_steps():
    assert percent_steps("10:60,50:120") == [
        {"allocation": 10000, "durationMillis": 60000},
        {"allocation": 50000, "durationMillis": 120000},
    ]
    with pytest.raises(ValueError):
        percent_steps("60:10")


def test_kind_clause():
    assert kind_clause("user") == {
        "contextKind": "user",
        "attribute": "kind",
        "op": "in",
        "values": ["user"],
    }


def test_start_release_uses_beta_header_and_body():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["headers"] = req.headers
        seen["json"] = req.read()
        return httpx.Response(201, json={"id": "r1", "status": "in_progress"})

    api = make_api(handler)
    body = api.guarded_release_body(
        original_variation_id="a",
        target_variation_id="b",
        rule_id="rule",
        steps=percent_steps("10:60"),
        metric_keys=["otel.http.latency"],
    )
    out = api.start_release("checkout-engine", body)
    assert out["id"] == "r1"
    assert seen["headers"]["LD-API-Version"] == "beta"
    assert b'"autoRollback": true' in seen["json"] or b'"autoRollback":true' in seen["json"]
    assert b'"ruleId": "rule"' in seen["json"] or b'"ruleId":"rule"' in seen["json"]


def test_semantic_patch_content_type():
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["ct"] = req.headers["Content-Type"]
        return httpx.Response(200, json={})

    api = make_api(handler)
    api.patch_flag("f", [{"kind": "turnFlagOn"}])
    assert seen["ct"] == "application/json; domain-model=launchdarkly.semanticpatch"


def test_retries_on_429(monkeypatch):
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(
                429, json={"message": "slow down"}, headers={"X-Ratelimit-Reset": "0"}
            )
        return httpx.Response(200, json={"items": []})

    monkeypatch.setattr("stage.ld_api.time.sleep", lambda s: None)
    api = make_api(handler)
    assert api.list_releases("f") == []
    assert calls["n"] == 2


def test_error_raises_with_body():
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"code": "health_checks_failed", "message": "no"})

    api = make_api(handler)
    with pytest.raises(LDApiError) as ei:
        api.start_release("f", {})
    assert ei.value.status == 400
    assert ei.value.body["code"] == "health_checks_failed"
