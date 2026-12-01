import json

import pytest


@pytest.fixture
def client(shop_app):
    module, _td = shop_app
    return module.app.test_client()


def test_healthz(client):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.get_json() == {"ok": True}


def test_checkout_v1(client):
    r = client.post("/api/checkout", json={"user": "u-1", "phone": True})
    assert r.status_code == 200
    body = r.get_json()
    assert body["variation"] == "v1"
    assert body["status"] == 200
    assert body["duration_ms"] >= 0


def test_checkout_v2_with_5xx(client, shop_app, monkeypatch):
    module, td = shop_app
    from shop.failure import FailureMode

    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(1))
    monkeypatch.setattr(module.failure_reader, "read", lambda: FailureMode("5xx", 3, rate=1.0))
    r = client.post("/api/checkout", json={"user": "u-2"})
    assert r.status_code == 500
    assert r.get_json()["variation"] == "v2"
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(0))


def test_checkout_v2_error_raises(client, shop_app, monkeypatch):
    module, td = shop_app
    from shop.failure import FailureMode

    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(1))
    monkeypatch.setattr(module.failure_reader, "read", lambda: FailureMode("error", 3, rate=1.0))
    published = []
    monkeypatch.setattr(module, "publish_event", lambda e: published.append(e))
    r = client.post("/api/checkout", json={"user": "u-3"})
    assert r.status_code == 500
    assert published and published[0]["s"] == 500 and published[0]["o"] == "error"
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(0))


def test_agent_hook_present(shop_app):
    import ldclient

    names = [h.metadata.name for h in ldclient.get()._config.hooks]
    assert "newrelic-hook" in names


def test_event_shape(shop_app):
    module, _ = shop_app
    from shop.failure import FailureMode

    e = module._event("u", "v2", 200, 350.0, False, FailureMode("latency", 2))
    assert e["o"] == "slow" and e["f"] == "latency"
    json.dumps(e)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"user": ""},
        {"user": "has space"},
        {"user": "x" * 65},
        {"user": 42},
        {"user": "<script>"},
    ],
)
def test_checkout_rejects_bad_user(client, payload):
    r = client.post("/api/checkout", json=payload)
    assert r.status_code == 400


def test_checkout_rejects_non_json(client):
    r = client.post("/api/checkout", data="hello", content_type="text/plain")
    assert r.status_code == 400


def test_phone_flag_must_be_boolean_true(client, shop_app, monkeypatch):
    module, _ = shop_app
    published = []
    monkeypatch.setattr(module, "publish_event", lambda e: published.append(e))
    client.post("/api/checkout", json={"user": "u-9", "phone": "yes"})
    client.post("/api/checkout", json={"user": "u-9", "phone": True})
    assert [e["p"] for e in published] == [False, True]


def test_variation_is_recorded_on_the_transaction_for_new_relic(client, shop_app, monkeypatch):
    module, td = shop_app
    from shop.failure import FailureMode

    tagged = []
    monkeypatch.setattr(
        module.newrelic.agent, "add_custom_attribute", lambda k, v: tagged.append((k, v))
    )
    client.post("/api/checkout", json={"user": "u-tag"})
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(1))
    monkeypatch.setattr(module.failure_reader, "read", lambda: FailureMode("error", 3, rate=1.0))
    client.post("/api/checkout", json={"user": "u-tag"})  # recorded even when the request raises
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(0))
    assert tagged == [("checkout.variation", "v1"), ("checkout.variation", "v2")]
