import re

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from stage.app import create_app
from stage.config import Settings
from stage.phones import ADJECTIVES, ANIMALS, COOKIE_NAME, Phones, make_nickname, qr_svg
from stage.store import MemoryStore
from tests.test_stage_rounds import FakeLD, release


class FakeShop:
    def __init__(self):
        self.calls = []
        self.reply = (200, {"variation": "v1", "status": 200, "duration_ms": 21.0})
        self.fail = False

    async def __call__(self, user_key):
        self.calls.append(user_key)
        if self.fail:
            raise httpx.ConnectError("shop down")
        return self.reply


def make_client(**overrides):
    settings = Settings(
        console_pin="4321",
        public_base_url="https://demo.example.com",
        phone_order_interval=overrides.pop("phone_order_interval", 0.0),
        **overrides,
    )
    shop = FakeShop()
    app = create_app(
        settings,
        ld=FakeLD([release("in_progress", started=1000)]),
        store=MemoryStore(),
        shop_order=shop,
        background=False,
    )
    return app, shop


def test_nicknames_come_only_from_the_word_lists():
    for _ in range(200):
        adjective, animal = make_nickname().split(" ")
        assert adjective in ADJECTIVES and animal in ANIMALS
    assert len(set(ADJECTIVES)) == len(ADJECTIVES) and len(set(ANIMALS)) == len(ANIMALS)


def test_join_sets_an_http_only_cookie_and_redirects_to_play():
    app, _ = make_client()
    with TestClient(app, follow_redirects=False) as c:
        r = c.get("/join")
        assert r.status_code == 303 and r.headers["location"] == "/play"
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(COOKIE_NAME + "=")
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        token = c.cookies.get(COOKIE_NAME)
        assert re.fullmatch(r"[0-9a-f]{32}", token)
        page = c.get("/play")
        assert page.status_code == 200
        nick = re.search(r'id="nick">([^<]+)<', page.text).group(1)
        assert nick.split(" ")[0] in ADJECTIVES
        assert "<input" not in page.text and "<textarea" not in page.text  # no free text
        again = c.get("/join")  # joining twice keeps the same session
        assert again.status_code == 303 and "set-cookie" in again.headers
        assert c.cookies.get(COOKIE_NAME) == token


def test_cookie_is_secure_over_https():
    app, _ = make_client()
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as c:
        assert "Secure" in c.get("/join").headers["set-cookie"]


def test_play_without_a_session_goes_to_join():
    app, _ = make_client()
    with TestClient(app, follow_redirects=False) as c:
        r = c.get("/play")
        assert r.status_code == 303 and r.headers["location"] == "/join"
        assert c.post("/play/order").status_code == 401
        c.cookies.set(COOKIE_NAME, "not-a-real-token!")
        assert c.post("/play/order").status_code == 401


def test_order_goes_to_shop_with_the_session_key_not_the_cookie():
    app, shop = make_client()
    with TestClient(app) as c:
        c.get("/join")
        token = c.cookies.get(COOKIE_NAME)
        r = c.post("/play/order")
        assert r.status_code == 200
        assert r.json() == {
            "outcome": "fast",
            "variation": "v1",
            "duration_ms": 21.0,
            "round": {"phase": "IDLE", "message": ""},
        }
        assert len(shop.calls) == 1
        assert re.fullmatch(r"phone-[0-9a-f]{12}", shop.calls[0])
        assert token not in shop.calls[0]


def test_slow_failed_and_offline_outcomes():
    app, shop = make_client()
    with TestClient(app) as c:
        c.get("/join")
        shop.reply = (200, {"variation": "v2", "status": 200, "duration_ms": 640.0})
        assert c.post("/play/order").json()["outcome"] == "slow"
        shop.reply = (500, {"variation": "v2", "status": 500, "duration_ms": 22.0})
        body = c.post("/play/order").json()
        assert body["outcome"] == "failed" and body["variation"] == "v2"
        # A raised exception in shop returns an HTML 500 with no JSON. The variation then
        # comes from the shop's own event for this user.
        shop.reply = (500, None)
        app.state.hub.ingest({"u": shop.calls[0], "v": "v2", "o": "error", "p": True})
        body = c.post("/play/order").json()
        assert body["outcome"] == "failed" and body["variation"] == "v2"
        shop.fail = True
        r = c.post("/play/order")
        assert r.status_code == 502 and r.json()["outcome"] == "offline"


def test_orders_are_rate_limited_per_session():
    app, shop = make_client(phone_order_interval=30.0)
    with TestClient(app) as c:
        c.get("/join")
        assert c.post("/play/order").status_code == 200
        limited = c.post("/play/order")
        assert limited.status_code == 429 and limited.json()["retry_ms"] > 0
        assert len(shop.calls) == 1


def test_sessions_are_capped():
    app, _ = make_client(phone_max_sessions=2)
    with TestClient(app, follow_redirects=False) as c:
        for _ in range(2):
            assert c.get("/join").status_code == 303
            c.cookies.clear()  # a different phone
        full = c.get("/join")
        assert full.status_code == 503 and "The rollout is full" in full.text
        assert "set-cookie" not in full.headers


def test_phone_round_reflects_the_controller_phase():
    app, _ = make_client()
    with TestClient(app) as c:
        c.get("/join")
        c.post(
            "/admin/round/start",
            json={"failure": "5xx", "severity": 3},
            headers={"X-Console-Pin": "4321"},
        )
        assert c.post("/play/order").json()["round"]["phase"] == "ROLLING"
        with c.websocket_connect("/ws/play") as ws:
            assert ws.receive_json() == {"round": {"phase": "ROLLING", "message": ""}}


def test_phone_websocket_needs_a_session():
    app, _ = make_client()
    with TestClient(app) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/ws/play") as ws:
                ws.receive_json()


def test_wall_gets_ring_and_nickname_only_for_real_sessions():
    app, shop = make_client()
    with TestClient(app) as c:
        c.get("/join")
        c.post("/play/order")
        hub = app.state.hub
        key = shop.calls[0]
        hub.ingest({"u": "swarm-00001", "v": "v1", "o": "ok", "p": False})
        hub.ingest({"u": "spoofed-phone", "v": "v1", "o": "ok", "p": True})  # no session
        hub.ingest({"u": key, "v": "v1", "o": "ok", "p": True})
        rings = hub.phone_rings()
        assert len(rings) == 1
        idx, nick = rings[0]
        assert idx == hub.registry.index[key] == 2
        assert nick.split(" ")[0] in ADJECTIVES
        assert hub.tick_message()["p"] == rings


def test_qr_code_is_svg_in_palette_colors_for_the_join_url():
    app, _ = make_client()
    with TestClient(app) as c:
        r = c.get("/qr.svg")
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert 'fill="#191919"' in r.text and 'fill="#ffffff"' in r.text
        wall = c.get("/wall").text
        assert "demo.example.com/join" in wall
    assert qr_svg("https://a.example/join") != qr_svg("https://b.example/join")


@pytest.mark.asyncio
async def test_inactive_phones_stop_counting():
    now = [0.0]
    phones = Phones(MemoryStore(), max_sessions=1, active_seconds=30, clock=lambda: now[0])
    first = await phones.join()
    assert first is not None and phones.active_count() == 1
    assert await phones.join() is None
    now[0] = 31.0
    assert phones.active_count() == 0 and phones.active_nicknames() == {}
    assert await phones.join() is not None
