"""Milestone 6: replay mode, the watchdog, startup cleanup, and LaunchDarkly outages."""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from stage.app import create_app
from stage.config import Settings
from stage.ld_api import LDApiError
from stage.replay import Player, Recorder
from stage.rounds import CAUGHT, IDLE, RESETTING, ROLLING, TIMEOUT, RoundState
from stage.store import MemoryStore
from tests.test_stage_rounds import FakeLD, make, release, wait_for_phase

REVERTED = release("reverted", "reverted_regression_detected", started=1000, ended=22500)


def tick(phase, changes=(), n=3, **round_fields):
    return {
        "t": "tick",
        "c": list(changes),
        "n": n,
        "p": [],
        "round": {
            "phase": phase,
            "round_id": "r1",
            "failure": "5xx",
            "severity": 3,
            **round_fields,
        },
        "nr": {"connected": True, "rows": []},
        "replay": None,
    }


def hello():
    return {
        "t": "hello",
        "users": {"n": 3, "s": "\x00\x00\x00", "p": []},
        "round": {"phase": "IDLE"},
        "nr": None,
        "replay": None,
    }


def record_a_round(directory, result="CAUGHT", round_id="r1"):
    rec = Recorder(directory)
    rec.observe(tick("IDLE"), hello)  # idle before the round: not recorded
    rec.observe(tick("ARMED", round_id=round_id), hello)
    rec.observe(tick("ROLLING", [0, 1], round_id=round_id), hello)
    rec.observe(tick("ROLLING", [1, 3], round_id=round_id), hello)
    rec.observe(
        tick(result, round_id=round_id, final_ms=21500, regressed_metric="otel.http.5XX"), hello
    )
    rec.observe(tick("RESETTING", round_id=round_id), hello)
    rec.observe(tick("IDLE", round_id=round_id), hello)
    return rec


# -- recorder -----------------------------------------------------------------------------


def test_recorder_saves_a_finished_round_and_nothing_else(tmp_path):
    rec = Recorder(tmp_path)
    for _ in range(5):
        rec.observe(tick("IDLE"), hello)
    assert rec.list() == []
    rec = record_a_round(tmp_path)
    metas = rec.list()
    assert len(metas) == 1
    assert metas[0]["result"] == "CAUGHT" and metas[0]["seconds"] == 21.5
    assert metas[0]["failure"] == "5xx" and metas[0]["recorded_at"]
    recording = rec.load()
    phases = [frame[1]["round"]["phase"] for frame in recording["frames"]]
    assert phases == ["ARMED", "ROLLING", "ROLLING", "CAUGHT", "RESETTING", "IDLE"]
    assert all(frame[1]["replay"] is None for frame in recording["frames"])  # recorded live


def test_recorder_ignores_a_round_with_no_result_and_prunes_old_files(tmp_path):
    rec = Recorder(tmp_path, keep=2)
    rec.observe(tick("ARMED"), hello)
    rec.observe(tick("IDLE"), hello)  # countdown cancelled: nothing worth replaying
    assert rec.list() == []
    for i in range(4):
        record_a_round(tmp_path, round_id=f"r{i}").keep = 2
        Recorder(tmp_path, keep=2)._save  # noqa: B018
    rec = Recorder(tmp_path, keep=2)
    record_a_round(tmp_path, round_id="last")
    Recorder(tmp_path, keep=2).observe(tick("IDLE"), hello)
    assert len(list(tmp_path.glob("*.json"))) <= 12


def test_load_prefers_the_newest_caught_round(tmp_path):
    record_a_round(tmp_path, result="CAUGHT", round_id="caught")
    record_a_round(tmp_path, result="SHIPPED", round_id="shipped")
    rec = Recorder(tmp_path)
    assert rec.load()["meta"]["result"] == "CAUGHT"
    assert rec.load("no-such-id") is None


# -- player -------------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_every_replayed_message_carries_the_recorded_run_marker(tmp_path):
    recording = record_a_round(tmp_path).load()
    sent, done = [], []

    async def broadcast(message):
        sent.append(message)

    async def on_done():
        done.append(True)

    player = Player(broadcast)
    assert player.badge() is None
    player.start(recording, on_done)
    assert player.playing
    await player._task
    assert done == [True] and not player.playing
    assert len(sent) == 1 + len(recording["frames"])
    assert sent[0]["t"] == "hello"
    for message in sent:  # CLAUDE.md rule 5
        assert (
            message["replay"]
            and message["replay"]["recorded_at"] == recording["meta"]["recorded_at"]
        )
    assert [m["round"]["phase"] for m in sent[1:]][3] == "CAUGHT"


@pytest.mark.asyncio
async def test_a_wall_joining_mid_replay_gets_the_replay_dots_and_the_marker(tmp_path):
    recording = record_a_round(tmp_path).load()
    recording["frames"] = recording["frames"][:3] + [[60_000, recording["frames"][3][1]]]

    async def broadcast(message):
        pass

    async def on_done():
        pass

    player = Player(broadcast)
    player.start(recording, on_done)
    await asyncio.sleep(0.05)
    late = player.hello()
    assert late["replay"] is not None
    assert [ord(ch) for ch in late["users"]["s"]] == [1, 3, 0]
    assert late["round"]["phase"] == "ROLLING"
    await player.stop()
    assert not player.playing


# -- replay through the app ---------------------------------------------------------------


@pytest.fixture
def app_with_recording(tmp_path):
    record_a_round(tmp_path)
    # Stretch the recording so the replay is still running while the test inspects it.
    path = next(tmp_path.glob("*.json"))
    data = json.loads(path.read_text())
    data["frames"][-1][0] = 60_000
    path.write_text(json.dumps(data))
    settings = Settings(console_pin="4321", recordings_dir=str(tmp_path), arm_countdown_seconds=30)
    app = create_app(
        settings,
        ld=FakeLD([release("in_progress", started=1000)]),
        store=MemoryStore(),
        background=False,
    )
    return app


def test_replay_needs_the_pin_blocks_rounds_and_touches_nothing_live(app_with_recording):
    pin = {"X-Console-Pin": "4321"}
    with TestClient(app_with_recording) as c:
        assert c.post("/admin/replay/start", json={}).status_code == 401
        state = c.get("/admin/state", headers=pin).json()
        assert state["replay"]["active"] is False and len(state["replay"]["recordings"]) == 1
        with c.websocket_connect("/ws/wall") as ws:
            assert ws.receive_json()["replay"] is None  # live
            assert c.post("/admin/replay/start", json={}, headers=pin).status_code == 201
            first = ws.receive_json()
            assert first["t"] == "hello" and first["replay"]["recorded_at"]
            assert c.get("/admin/state", headers=pin).json()["replay"]["active"] is True
            body = {"failure": "5xx", "severity": 3, "initials": "ABC"}
            blocked = c.post("/admin/round/arm", json=body, headers=pin)
            assert (
                blocked.status_code == 409
                and blocked.json()["error"] == "A recorded run is playing"
            )
            assert c.post("/admin/round/start", json=body, headers=pin).status_code == 409
            assert c.post("/admin/replay/start", json={}, headers=pin).status_code == 409
            c.get("/join")
            assert c.post("/play/order").json()["round"]["phase"] == "REPLAY"
            assert c.post("/admin/replay/stop", headers=pin).json() == {"replay": None}
        ld = app_with_recording.state.controller.ld
        assert not [call for call in ld.calls if call[0] in ("start", "stop", "patch")]
        assert app_with_recording.state.controller.leaderboard == []
        assert c.get("/admin/state", headers=pin).json()["replay"]["active"] is False


def test_replay_without_a_recording_says_so(tmp_path):
    app = create_app(
        Settings(console_pin="4321", recordings_dir=str(tmp_path / "empty")),
        ld=FakeLD([]),
        store=MemoryStore(),
        background=False,
    )
    with TestClient(app) as c:
        r = c.post("/admin/replay/start", json={}, headers={"X-Console-Pin": "4321"})
        assert r.status_code == 404 and r.json()["error"] == "No recorded run is available yet"


def test_wall_page_has_the_badge_and_it_starts_hidden(app_with_recording):
    with TestClient(app_with_recording) as c:
        html = c.get("/wall").text
        assert 'id="replay-badge" role="status" hidden' in html and "Recorded run" in html
        js = c.get("/static/wall.js").text
        assert "renderReplay(msg.replay)" in js


# -- controller hardening -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_watchdog_restarts_a_dead_watcher():
    controller, _, _, _ = make([release("in_progress", started=1000), REVERTED])
    object.__setattr__(controller.settings, "result_hold_seconds", 0.03)
    await controller.start("5xx", 3)
    controller._task.cancel()  # the watcher dies
    await asyncio.sleep(0.02)
    assert controller.state.phase == ROLLING and controller._task.done()
    await controller.ensure_alive()
    await wait_for_phase(controller, CAUGHT)
    await wait_for_phase(controller, IDLE)


@pytest.mark.asyncio
async def test_watchdog_finishes_a_round_stuck_after_its_result():
    controller, _, store, _ = make([REVERTED])
    store.failure = object()
    controller.state = RoundState(phase=RESETTING, round_id="x")
    await controller.ensure_alive()
    await wait_for_phase(controller, IDLE)
    assert store.failure is None


@pytest.mark.asyncio
async def test_watchdog_leaves_a_healthy_round_alone():
    controller, ld, _, _ = make([release("in_progress", started=1000)])
    await controller.start("5xx", 3)
    task = controller._task
    await controller.ensure_alive()
    assert controller._task is task
    task.cancel()


@pytest.mark.asyncio
async def test_startup_stops_a_release_nobody_is_watching():
    controller, ld, store, _ = make([release("in_progress")])
    ld.active = {"id": "orphan"}
    ld.rule_variation = 1
    store.failure = object()
    await controller.load()
    await controller._task
    assert controller.state.phase == IDLE
    assert (
        "stop",
        "roll_back_all_phases_and_remove_pending_phases",
        "Stopped at startup: no round was in progress",
    ) in ld.calls
    assert ("patch", "updateRuleVariationOrRollout", "id-v1") in ld.calls
    assert store.failure is None


@pytest.mark.asyncio
async def test_startup_cleanup_survives_launchdarkly_being_down():
    controller, ld, store, _ = make([release("in_progress")])

    def down(flag_key):
        raise LDApiError(503, {"message": "down"}, "GET", "/releases")

    ld.active_release = down
    await controller.load()
    await controller._task
    assert controller.state.phase == IDLE


@pytest.mark.asyncio
async def test_round_ends_without_claiming_a_rollback_when_launchdarkly_goes_silent():
    controller, ld, store, _ = make([release("in_progress", started=1000)], round_timeout_seconds=0)
    object.__setattr__(controller.settings, "unreachable_grace_seconds", 0.05)
    object.__setattr__(controller.settings, "result_hold_seconds", 0.03)
    await controller.start("5xx", 3, "ABC")

    def down(*args, **kwargs):
        raise LDApiError(503, {"message": "down"}, "GET", "/x")

    ld.get_release = down
    ld.stop_release = down
    ld.active_release = down
    seen = []
    await wait_for_phase(controller, TIMEOUT, seen)
    assert controller.state.message == "Round ended. LaunchDarkly did not answer."
    assert CAUGHT not in seen and controller.leaderboard == []
    await wait_for_phase(controller, IDLE)
    assert store.failure is None  # nobody is still being hurt


@pytest.mark.asyncio
async def test_state_survives_a_round_trip_through_json():
    state = RoundState(phase=ROLLING, round_id="abc", initials="KEV", release_id="r", severity=2)
    assert RoundState.from_json(state.to_json()) == state
    assert RoundState.from_json(json.dumps({"phase": "CAUGHT", "unknown_field": 1})).phase == CAUGHT
