"""Milestone 4: the armed state, initials, the leaderboard, and operator controls."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from stage.app import create_app
from stage.config import Settings
from stage.ld_api import LDApiError
from stage.rounds import (
    ARMED,
    BLOCKED_INITIALS,
    CAUGHT,
    IDLE,
    ROLLING,
    SHIPPED,
    TIMEOUT,
    RoundBusy,
    RoundError,
    RoundState,
    clean_initials,
    leaderboard_sort_key,
)
from stage.store import MemoryStore
from tests.test_stage_rounds import FakeLD, make, release, wait_for_phase

REVERTED = release(
    "reverted",
    "reverted_regression_detected",
    started=1000,
    ended=22500,
    metrics={"otel.http.5XX": "regressed", "otel.http.error": "ok", "otel.http.latency": "ok"},
)


def fast(controller, **more):
    for key, value in {"result_hold_seconds": 0.03, "arm_countdown_seconds": 0.03, **more}.items():
        object.__setattr__(controller.settings, key, value)


def test_initials_are_three_letters_and_not_blocked():
    assert clean_initials("abc") == "ABC"
    assert clean_initials(" kc ".replace(" ", "") + "X") == "KCX"
    for bad in ("", "AB", "ABCD", "A1C", "A C", "ÄBC", None, 123):
        with pytest.raises(RoundError):
            clean_initials(bad)
    for blocked in ("ASS", "fuk", "KKK"):
        assert blocked.upper() in BLOCKED_INITIALS
        with pytest.raises(RoundError):
            clean_initials(blocked)


@pytest.mark.asyncio
async def test_arm_counts_down_then_starts_the_release():
    controller, ld, store, _ = make([release("in_progress", started=1000)])
    fast(controller, arm_countdown_seconds=0.08)
    state = await controller.arm("5xx", 3, "abc")
    assert state.phase == ARMED and state.initials == "ABC"
    public = controller.public()
    assert 0 < public["countdown_ms"] <= 80
    assert store.failure is None  # nothing is broken until the release starts
    assert not [c for c in ld.calls if c[0] == "start"]
    with pytest.raises(RoundBusy):
        await controller.arm("5xx", 3, "XYZ")
    await wait_for_phase(controller, ROLLING)
    assert store.failure.kind == "5xx"
    assert "by ABC" in [c for c in ld.calls if c[0] == "start"][0][1]["comment"]
    controller._task.cancel()


@pytest.mark.asyncio
async def test_abort_during_countdown_starts_nothing():
    controller, ld, store, _ = make([release("in_progress", started=1000)])
    fast(controller, arm_countdown_seconds=0.05)
    await controller.arm("latency", 2, "ABC")
    await controller.abort()
    assert controller.state.phase == IDLE and controller.state.message == "Round cancelled"
    await asyncio.sleep(0.1)
    assert controller.state.phase == IDLE
    assert not [c for c in ld.calls if c[0] == "start"]
    assert store.failure is None


@pytest.mark.asyncio
async def test_arm_rejects_bad_choices_before_arming():
    controller, _, _, _ = make([release("in_progress")])
    for args in (
        ("meltdown", 1, "ABC"),
        ("latency", 7, "ABC"),
        ("latency", 1, "AB"),
        ("5xx", 1, "ASS"),
    ):
        with pytest.raises(RoundError):
            await controller.arm(*args)
    assert controller.state.phase == IDLE


@pytest.mark.asyncio
async def test_start_failure_after_countdown_returns_to_idle_cleanly():
    controller, ld, store, _ = make([release("in_progress")])
    fast(controller)
    ld.start_error = LDApiError(400, {"code": "health_checks_failed"}, "POST", "/releases")
    await controller.arm("latency", 2, "ABC")
    await wait_for_phase(controller, IDLE)
    assert controller.state.message == "LaunchDarkly did not start the release"
    assert store.failure is None


@pytest.mark.asyncio
async def test_caught_round_goes_on_the_leaderboard_with_launchdarkly_time():
    controller, _, store, tracker = make([release("in_progress", started=1000), REVERTED])
    fast(controller)
    await controller.arm("5xx", 3, "ABC")
    await wait_for_phase(controller, ROLLING)
    for user in ("a", "b", "c"):
        tracker.observe({"u": user, "v": "v2", "o": "error"})
    tracker.observe({"u": "d", "v": "v1", "o": "ok"})
    await wait_for_phase(controller, CAUGHT)
    assert controller.leaderboard == [
        {
            "initials": "ABC",
            "failure": "5xx",
            "severity": 3,
            "time_ms": 21500,
            "affected": 3,
            "protected": 1,
            "round_id": controller.state.round_id,
        }
    ]
    assert json.loads(store.leaderboard) == controller.leaderboard
    assert controller.public()["leaderboard"][0]["initials"] == "ABC"
    await wait_for_phase(controller, IDLE)
    assert controller.rounds_finished == 1


@pytest.mark.asyncio
async def test_shipped_and_ended_rounds_do_not_score():
    done = release("completed", "completed_automatic", started=1000, ended=91000, step=2)
    controller, _, _, _ = make([done])
    fast(controller)
    await controller.arm("none", 0, "ABC")
    await wait_for_phase(controller, SHIPPED)
    assert controller.leaderboard == []

    manual = release("reverted", "reverted_manual", started=1000, ended=5000)
    controller, _, _, _ = make([manual])
    fast(controller)
    await controller.arm("error", 2, "ABC")
    await wait_for_phase(controller, TIMEOUT)
    assert controller.leaderboard == []


@pytest.mark.asyncio
async def test_rounds_without_initials_do_not_score():
    controller, _, _, _ = make([REVERTED])
    fast(controller)
    await controller.start("5xx", 3)  # make round, no player
    await wait_for_phase(controller, CAUGHT)
    assert controller.leaderboard == []


def test_leaderboard_orders_by_users_affected_then_time():
    entries = [
        {"initials": "LOW", "affected": 10, "time_ms": 90000},
        {"initials": "TOP", "affected": 300, "time_ms": 20000},
        {"initials": "TIE", "affected": 300, "time_ms": 40000},
    ]
    assert [e["initials"] for e in sorted(entries, key=leaderboard_sort_key)] == [
        "TIE",
        "TOP",
        "LOW",
    ]


@pytest.mark.asyncio
async def test_operator_reset_stops_the_release_and_cleans_up():
    controller, ld, store, _ = make([release("in_progress", started=1000)])
    fast(controller)
    await controller.start("latency", 2, "ABC")
    ld.active = {"id": "rel-1"}
    ld.rule_variation = 1
    await controller.reset()
    assert controller.state.phase == IDLE and controller.state.message == "Reset by operator"
    assert store.failure is None
    assert ("stop", "roll_back_all_phases_and_remove_pending_phases", "Operator reset") in ld.calls
    assert ("patch", "updateRuleVariationOrRollout", "id-v1") in ld.calls
    await asyncio.sleep(0.05)
    assert controller.state.phase == IDLE  # the cancelled watcher does not move the phase


@pytest.mark.asyncio
async def test_restart_while_armed_returns_to_idle_and_keeps_the_leaderboard():
    controller, _, store, _ = make([release("in_progress")])
    store.round = RoundState(phase=ARMED, failure="5xx", severity=3, initials="ABC").to_json()
    store.leaderboard = json.dumps([{"initials": "OLD", "affected": 5, "time_ms": 1000}])
    await controller.load()
    assert controller.state.phase == IDLE
    assert controller.leaderboard[0]["initials"] == "OLD"


@pytest.fixture
def client():
    settings = Settings(console_pin="4321", poll_seconds=0.01, arm_countdown_seconds=30)
    app = create_app(
        settings,
        ld=FakeLD([release("in_progress", started=1000)]),
        store=MemoryStore(),
        background=False,
    )
    with TestClient(app) as c:
        yield c


def test_console_page_has_no_text_field_for_attendees(client):
    r = client.get("/console")
    assert r.status_code == 200
    # The only input is the operator's PIN. Initials are picked with buttons.
    assert r.text.count("<input") == 1 and 'type="password"' in r.text
    assert "4321" not in r.text


def test_arm_and_reset_need_the_pin(client):
    body = {"failure": "5xx", "severity": 3, "initials": "ABC"}
    assert client.post("/admin/round/arm", json=body).status_code == 401
    assert client.post("/admin/round/reset").status_code == 401
    pin = {"X-Console-Pin": "4321"}
    r = client.post("/admin/round/arm", json=body, headers=pin)
    assert r.status_code == 201
    assert r.json()["round"]["phase"] == "ARMED" and r.json()["round"]["initials"] == "ABC"
    assert client.post("/admin/round/arm", json=body, headers=pin).status_code == 409
    state = client.get("/admin/state", headers=pin).json()
    assert state["failure_active"] is False and state["leaderboard"] == []
    assert client.post("/admin/round/abort", headers=pin).json()["round"]["phase"] == "IDLE"
    bad = client.post(
        "/admin/round/arm", json={"failure": "5xx", "severity": 3, "initials": "A"}, headers=pin
    )
    assert bad.status_code == 400
    assert client.post("/admin/round/reset", headers=pin).json()["round"]["phase"] == "IDLE"


def test_clearing_the_leaderboard_needs_the_pin(client):
    assert client.post("/admin/leaderboard/clear").status_code == 401
    r = client.post("/admin/leaderboard/clear", headers={"X-Console-Pin": "4321"})
    assert r.status_code == 200 and r.json() == {"leaderboard": []}


@pytest.mark.asyncio
async def test_clear_leaderboard_empties_memory_and_store():
    controller, _, store, _ = make([REVERTED])
    fast(controller)
    await controller.start("5xx", 3, "ABC")
    await wait_for_phase(controller, CAUGHT)
    assert len(controller.leaderboard) == 1
    await controller.clear_leaderboard()
    assert controller.leaderboard == [] and store.leaderboard == "[]"
    assert controller.public()["leaderboard"] == []
