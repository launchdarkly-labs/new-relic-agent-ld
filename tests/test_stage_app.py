import pytest
from fastapi.testclient import TestClient

from stage.app import create_app
from stage.config import Settings
from stage.store import MemoryStore
from tests.test_stage_rounds import FakeLD, release


@pytest.fixture
def client():
    settings = Settings(console_pin="4321", poll_seconds=0.01, result_hold_seconds=0)
    ld = FakeLD([release("in_progress", started=1000)])
    app = create_app(settings, ld=ld, store=MemoryStore(), background=False)
    with TestClient(app) as c:
        yield c


def test_wall_page_renders_with_true_source_labels(client):
    r = client.get("/wall")
    assert r.status_code == 200
    assert "from the LaunchDarkly API" in r.text
    assert "from the shop event stream" in r.text
    assert "queried from New Relic" in r.text
    # No logo files are supplied, so no logo is drawn. The only images are the QR code.
    assert 'alt="LaunchDarkly"' not in r.text and 'alt="New Relic"' not in r.text
    assert r.text.count("<img") == r.text.count('src="/qr.svg"') == 2


def test_healthz(client):
    assert client.get("/healthz").json() == {"ok": True, "phase": "IDLE"}


def test_admin_needs_the_pin(client):
    assert client.get("/admin/state").status_code == 401
    assert client.get("/admin/state", headers={"X-Console-Pin": "0000"}).status_code == 401
    assert client.post("/admin/round/start", json={}).status_code == 401
    assert client.post("/admin/round/abort").status_code == 401
    assert client.get("/admin/state", headers={"X-Console-Pin": "4321"}).status_code == 200


def test_admin_is_closed_when_no_pin_is_configured():
    app = create_app(Settings(console_pin=""), ld=FakeLD([]), store=MemoryStore(), background=False)
    with TestClient(app) as c:
        assert c.get("/admin/state", headers={"X-Console-Pin": ""}).status_code == 503


def test_start_round_and_conflict(client):
    pin = {"X-Console-Pin": "4321"}
    r = client.post("/admin/round/start", json={"failure": "latency", "severity": 2}, headers=pin)
    assert r.status_code == 201
    assert r.json()["round"]["phase"] == "ROLLING"
    again = client.post(
        "/admin/round/start", json={"failure": "latency", "severity": 2}, headers=pin
    )
    assert again.status_code == 409
    bad = client.post("/admin/round/start", json={"failure": "nope", "severity": 1}, headers=pin)
    assert bad.status_code in (400, 409)


def test_wall_websocket_sends_hello(client):
    with client.websocket_connect("/ws/wall") as ws:
        hello = ws.receive_json()
        assert hello["t"] == "hello"
        assert hello["users"] == {"n": 0, "s": "", "p": []}
        assert hello["round"]["phase"] == "IDLE"
