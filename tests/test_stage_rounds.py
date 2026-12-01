import asyncio

import pytest

from stage.config import Settings
from stage.ld_api import LDApi, LDApiError
from stage.registry import RoundTracker
from stage.rounds import (
    CAUGHT,
    IDLE,
    ROLLING,
    SHIPPED,
    TIMEOUT,
    RoundBusy,
    RoundController,
    RoundError,
    RoundState,
)
from stage.store import MemoryStore


class FakeLD(LDApi):
    """Scripted LaunchDarkly. Each get_release call returns the next scripted release."""

    def __init__(self, script):
        self.project = "p"
        self.env = "production"
        self.script = list(script)
        self.calls = []
        self.rule_variation = 0
        self.start_error = None
        self.active = None

    def get_flag(self, flag_key):
        return {
            "variations": [{"_id": "id-v1", "value": "v1"}, {"_id": "id-v2", "value": "v2"}],
            "environments": {
                "production": {
                    "rules": [
                        {
                            "_id": "rule-1",
                            "description": "Guarded rollout audience",
                            "variation": self.rule_variation,
                        }
                    ]
                }
            },
        }

    def active_release(self, flag_key):
        return self.active

    def start_release(self, flag_key, body):
        self.calls.append(("start", body))
        if self.start_error:
            raise self.start_error
        return release("in_progress", started=1000)

    def get_release(self, flag_key, release_id, expand_metrics=False):
        self.calls.append(("get", release_id))
        return self.script.pop(0) if len(self.script) > 1 else self.script[0]

    def stop_release(self, flag_key, release_id, resolution="", comment=""):
        self.calls.append(("stop", resolution, comment))
        self.active = None
        self.script = [release("reverted", "reverted_manual", started=1000, ended=9000)]
        return self.script[0]

    def patch_flag(self, flag_key, instructions, comment=""):
        self.calls.append(("patch", instructions[0]["kind"], instructions[0]["variationId"]))
        self.rule_variation = 0
        return {}


def release(status, reason=None, *, started=None, ended=None, step=0, metrics=None):
    return {
        "id": "rel-1",
        "status": status,
        "statusReason": reason,
        "startedAt": started,
        "endedAt": ended,
        "phases": [
            {
                "currentStepIndex": step,
                "steps": [{"allocation": 10000}, {"allocation": 25000}, {"allocation": 50000}],
                "metricStatuses": metrics
                or {"otel.http.5XX": "ok", "otel.http.error": "ok", "otel.http.latency": "ok"},
            }
        ],
    }


def make(script, **overrides):
    settings = Settings(
        ld_flag_key="checkout-engine",
        poll_seconds=0.01,
        result_hold_seconds=0,
        cooldown_seconds=0,
        **overrides,
    )
    ld = FakeLD(script)
    store = MemoryStore()
    tracker = RoundTracker()
    return RoundController(ld, store, settings, tracker), ld, store, tracker


async def wait_for_phase(controller, phase, seen=None):
    for _ in range(400):
        if seen is not None and controller.state.phase not in seen:
            seen.append(controller.state.phase)
        if controller.state.phase == phase:
            return
        await asyncio.sleep(0.005)
    raise AssertionError(f"never reached {phase}, stuck in {controller.state.phase}")


@pytest.mark.asyncio
async def test_regression_becomes_caught_with_launchdarkly_times():
    reverted = release(
        "reverted",
        "reverted_regression_detected",
        started=1000,
        ended=25300,
        metrics={"otel.http.5XX": "ok", "otel.http.error": "ok", "otel.http.latency": "regressed"},
    )
    controller, ld, store, tracker = make([release("in_progress", started=1000), reverted])
    object.__setattr__(controller.settings, "result_hold_seconds", 0.05)
    state = await controller.start("latency", 2)
    assert state.phase == ROLLING
    assert store.failure.kind == "latency" and store.failure.severity == 2
    start_body = ld.calls[0][1]
    assert start_body["phases"][0]["ruleId"] == "rule-1"
    assert all(m["autoRollback"] for m in start_body["metrics"])

    await wait_for_phase(controller, CAUGHT)
    public = controller.public()
    assert public["final_ms"] == 24300  # LaunchDarkly endedAt - startedAt, not our clock
    assert public["elapsed_ms"] == 24300
    assert public["regressed_metric"] == "otel.http.latency"
    assert public["message"] == "Rolled back by LaunchDarkly"

    await wait_for_phase(controller, IDLE)
    assert store.failure is None
    assert store.failure_history[-1] == "clear"


@pytest.mark.asyncio
async def test_in_progress_is_never_shown_as_caught():
    controller, ld, _, _ = make([release("in_progress", started=1000, step=1)])
    await controller.start("5xx", 3)
    await asyncio.sleep(0.08)
    assert controller.state.phase == ROLLING
    assert controller.public()["allocation_pct"] == 25.0
    assert controller.public()["step_index"] == 1
    controller._task.cancel()


@pytest.mark.asyncio
async def test_completed_becomes_shipped_and_rule_is_reset():
    done = release("completed", "completed_automatic", started=1000, ended=91000, step=2)
    controller, ld, store, _ = make([done])
    object.__setattr__(controller.settings, "result_hold_seconds", 0.05)
    await controller.start("none", 0)
    assert store.failure is None  # a good release sets no failure mode
    ld.rule_variation = 1  # a completed release leaves the rule on v2
    await wait_for_phase(controller, SHIPPED)
    assert controller.public()["allocation_pct"] == 100.0
    await wait_for_phase(controller, IDLE)
    assert ("patch", "updateRuleVariationOrRollout", "id-v1") in ld.calls


@pytest.mark.asyncio
async def test_timeout_stops_the_release_through_the_api():
    controller, ld, _, _ = make([release("in_progress", started=1000)], round_timeout_seconds=0)
    object.__setattr__(controller.settings, "result_hold_seconds", 0.05)
    await controller.start("latency", 1)
    await wait_for_phase(controller, TIMEOUT)
    stops = [c for c in ld.calls if c[0] == "stop"]
    assert len(stops) == 1
    assert stops[0][2] == "Round ended by operator"
    assert controller.public()["message"] == "Round ended by operator"
    await wait_for_phase(controller, IDLE)


@pytest.mark.asyncio
async def test_manual_revert_is_not_a_catch():
    manual = release("reverted", "reverted_manual", started=1000, ended=5000)
    controller, _, _, _ = make([manual])
    object.__setattr__(controller.settings, "result_hold_seconds", 0.05)
    await controller.start("error", 2)
    await wait_for_phase(controller, TIMEOUT)
    assert controller.state.phase != CAUGHT


@pytest.mark.asyncio
async def test_one_round_at_a_time():
    controller, _, _, _ = make([release("in_progress", started=1000)])
    await controller.start("latency", 2)
    with pytest.raises(RoundBusy):
        await controller.start("latency", 2)
    controller._task.cancel()


@pytest.mark.asyncio
async def test_start_failure_clears_failure_mode_and_stays_idle():
    controller, ld, store, _ = make([release("in_progress")])
    ld.start_error = LDApiError(400, {"code": "health_checks_failed"}, "POST", "/releases")
    with pytest.raises(RoundError) as ei:
        await controller.start("latency", 2)
    assert ei.value.detail == {"code": "health_checks_failed"}
    assert controller.state.phase == IDLE
    assert store.failure is None


@pytest.mark.asyncio
async def test_rejects_bad_input():
    controller, _, _, _ = make([release("in_progress")])
    with pytest.raises(RoundError):
        await controller.start("meltdown", 1)
    with pytest.raises(RoundError):
        await controller.start("latency", 9)
    assert controller.state.phase == IDLE


@pytest.mark.asyncio
async def test_a_leftover_release_is_stopped_before_a_new_round():
    controller, ld, _, _ = make([release("in_progress", started=1000)])
    ld.active = {"id": "leftover"}
    await controller.start("latency", 1)
    stops = [c for c in ld.calls if c[0] == "stop"]
    assert stops and stops[0][2] == "Leftover release stopped"
    assert ld.calls.index(stops[0]) < ld.calls.index([c for c in ld.calls if c[0] == "start"][0])
    controller._task.cancel()


@pytest.mark.asyncio
async def test_restart_resumes_a_rolling_round():
    reverted = release("reverted", "reverted_regression_detected", started=1000, ended=31000)
    controller, ld, store, _ = make([reverted])
    object.__setattr__(controller.settings, "result_hold_seconds", 0.05)
    store.round = RoundState(
        phase=ROLLING, round_id="abc", failure="5xx", severity=2, release_id="rel-1"
    ).to_json()
    await controller.load()
    await wait_for_phase(controller, CAUGHT)
    assert controller.public()["final_ms"] == 30000
