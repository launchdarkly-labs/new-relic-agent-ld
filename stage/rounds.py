"""The round: one guarded release from start to LaunchDarkly's verdict.

stage starts and stops the release through the LaunchDarkly REST API and reads its status
back. A rollback is shown only when LaunchDarkly reports one (CLAUDE.md rule 5): the CAUGHT
phase is entered only on status ``reverted`` with reason ``reverted_regression_detected``, and
the round time is LaunchDarkly's ``endedAt`` minus ``startedAt``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from typing import Any, Protocol

from shop.failure import KINDS, FailureMode
from stage.config import Settings
from stage.ld_api import ROLL_BACK, TERMINAL_STATUSES, LDApiError, percent_steps
from stage.registry import RoundTracker

log = logging.getLogger("stage.rounds")

IDLE = "IDLE"
ROLLING = "ROLLING"
CAUGHT = "CAUGHT"
SHIPPED = "SHIPPED"
TIMEOUT = "TIMEOUT"
RESETTING = "RESETTING"
RESULT_PHASES = (CAUGHT, SHIPPED, TIMEOUT)

OPERATOR_MESSAGE = "Round ended by operator"
REASON_MESSAGES = {
    "reverted_manual": OPERATOR_MESSAGE,
    "reverted_insufficient_data": "Round ended. Not enough data to judge the release.",
    "reverted_discarded": "Round ended. The flag changed during the rollout.",
}


class RoundBusy(RuntimeError):
    pass


class RoundError(RuntimeError):
    def __init__(self, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.detail = detail


class Store(Protocol):
    async def load_round(self) -> str | None: ...
    async def save_round(self, payload: str) -> None: ...
    async def set_failure(self, mode: FailureMode) -> None: ...
    async def clear_failure(self) -> None: ...


@dataclass
class RoundState:
    phase: str = IDLE
    round_id: str = ""
    failure: str = "none"
    severity: int = 0
    release_id: str | None = None
    ld_status: str | None = None
    ld_reason: str | None = None
    step_index: int | None = None
    step_count: int = 0
    allocation_pct: float = 0.0
    metric_statuses: dict[str, str] = field(default_factory=dict)
    regressed_metric: str | None = None
    started_at_ms: int | None = None
    ended_at_ms: int | None = None
    local_started: float | None = None
    final_ms: int | None = None
    message: str = ""
    counts: dict[str, int] = field(default_factory=dict)

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, raw: str | None) -> RoundState:
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
        except ValueError:
            return cls()
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known)


class RoundController:
    def __init__(
        self,
        ld: Any,
        store: Store,
        settings: Settings,
        tracker: RoundTracker,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.ld = ld
        self.store = store
        self.settings = settings
        self.tracker = tracker
        self.clock = clock
        self.sleep = sleep
        self.state = RoundState()
        self.wake = asyncio.Event()
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._timeout_requested = False

    # -- helpers ---------------------------------------------------------------------------

    async def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return await asyncio.to_thread(fn, *args, **kwargs)

    async def _set(self, **changes: Any) -> None:
        before = self.state.phase
        for key, value in changes.items():
            setattr(self.state, key, value)
        self.state.counts = self.tracker.counts()
        await self.store.save_round(self.state.to_json())
        if "phase" in changes and changes["phase"] != before:
            log.info(
                "round phase",
                extra={
                    "extra_fields": {
                        "round_id": self.state.round_id,
                        "from": before,
                        "to": self.state.phase,
                        "failure": self.state.failure,
                        "severity": self.state.severity,
                        "ld_status": self.state.ld_status,
                        "ld_reason": self.state.ld_reason,
                        "final_ms": self.state.final_ms,
                    }
                },
            )

    def public(self) -> dict[str, Any]:
        s = self.state
        if s.phase == ROLLING and s.local_started is not None:
            elapsed_ms = int((self.clock() - s.local_started) * 1000)
        else:
            elapsed_ms = s.final_ms or 0
        counts = self.tracker.counts() if s.phase == ROLLING else (s.counts or {})
        return {
            "phase": s.phase,
            "round_id": s.round_id,
            "failure": s.failure,
            "severity": s.severity,
            "ld_status": s.ld_status,
            "ld_reason": s.ld_reason,
            "step_index": s.step_index,
            "step_count": s.step_count,
            "allocation_pct": s.allocation_pct,
            "metric_statuses": s.metric_statuses,
            "regressed_metric": s.regressed_metric,
            "elapsed_ms": elapsed_ms,
            "final_ms": s.final_ms,
            "message": s.message,
            "counts": counts,
        }

    # -- lifecycle -------------------------------------------------------------------------

    async def load(self) -> None:
        """Restore state after a restart and pick the round back up."""
        self.state = RoundState.from_json(await self.store.load_round())
        if self.state.phase == ROLLING and self.state.release_id:
            self.tracker.begin()
            self._task = asyncio.create_task(self._watch())
        elif self.state.phase in RESULT_PHASES or self.state.phase == RESETTING:
            self._task = asyncio.create_task(self._finish())

    async def start(self, failure: str, severity: int) -> RoundState:
        if failure not in KINDS:
            raise RoundError(f"unknown failure mode {failure!r}")
        if failure != "none" and severity not in (1, 2, 3):
            raise RoundError("severity must be 1, 2, or 3")
        async with self._lock:
            if self.state.phase != IDLE:
                raise RoundBusy(f"a round is in phase {self.state.phase}")
            flag_key = self.settings.ld_flag_key
            flag = await self._call(self.ld.get_flag, flag_key)
            ids = self.ld.variation_ids(flag)
            rule = self.ld.find_rule(flag, self.settings.rule_description)
            if rule is None:
                raise RoundError("rollout rule is missing; run scripts/setup_ld.py")
            if await self._call(self.ld.active_release, flag_key):
                raise RoundError("a release is already active on the flag")
            if rule.get("variation") != 0 or rule.get("rollout"):
                await self._reset_rule(rule["_id"], ids["v1"])

            mode = FailureMode(kind=failure, severity=severity if failure != "none" else 0)
            if failure == "none":
                await self.store.clear_failure()
            else:
                await self.store.set_failure(mode)

            steps = percent_steps(self.settings.round_steps)
            body = self.ld.guarded_release_body(
                original_variation_id=ids["v1"],
                target_variation_id=ids["v2"],
                rule_id=rule["_id"],
                steps=steps,
                metric_keys=self.settings.metric_keys,
                comment=f"Break the Release round: {failure} severity {mode.severity}",
            )
            try:
                release = await self._call(self.ld.start_release, flag_key, body)
            except LDApiError as exc:
                await self.store.clear_failure()
                raise RoundError("LaunchDarkly did not start the release", exc.body) from exc

            self.tracker.begin()
            self._timeout_requested = False
            self.state = RoundState(round_id=uuid.uuid4().hex[:8])
            await self._set(
                phase=ROLLING,
                failure=failure,
                severity=mode.severity,
                release_id=release["id"],
                step_count=len(steps),
                local_started=self.clock(),
                message="",
            )
            self._apply(release)
            await self._set()
            self._task = asyncio.create_task(self._watch())
            return self.state

    async def abort(self) -> None:
        """Operator stop. LaunchDarkly records it as a manual revert."""
        if self.state.phase != ROLLING or not self.state.release_id:
            return
        self._timeout_requested = True
        await self._call(
            self.ld.stop_release,
            self.settings.ld_flag_key,
            self.state.release_id,
            ROLL_BACK,
            OPERATOR_MESSAGE,
        )
        self.wake.set()

    # -- release tracking ------------------------------------------------------------------

    def _apply(self, release: dict[str, Any]) -> None:
        s = self.state
        s.ld_status = release.get("status")
        s.ld_reason = release.get("statusReason")
        phases = release.get("phases") or [{}]
        phase = phases[0]
        steps = phase.get("steps") or []
        s.step_count = len(steps) or s.step_count
        s.step_index = phase.get("currentStepIndex")
        if s.step_index is not None and s.step_index < len(steps):
            s.allocation_pct = steps[s.step_index].get("allocation", 0) / 1000.0
        s.metric_statuses = dict(phase.get("metricStatuses") or {})
        regressed = [k for k, v in s.metric_statuses.items() if v == "regressed"]
        s.regressed_metric = regressed[0] if regressed else None
        s.started_at_ms = release.get("startedAt") or s.started_at_ms
        s.ended_at_ms = release.get("endedAt") or s.ended_at_ms
        if s.started_at_ms and s.ended_at_ms:
            s.final_ms = int(s.ended_at_ms - s.started_at_ms)

    async def refresh(self) -> bool:
        """Fetch the release from LaunchDarkly. Returns True when it has ended."""
        release = await self._call(
            self.ld.get_release, self.settings.ld_flag_key, self.state.release_id
        )
        self._apply(release)
        status = self.state.ld_status
        if status not in TERMINAL_STATUSES:
            await self._set()
            return False
        self.tracker.end()
        if status == "completed":
            await self._set(phase=SHIPPED, allocation_pct=100.0, message="Release shipped")
        elif self.state.ld_reason == "reverted_regression_detected":
            await self._set(phase=CAUGHT, message="Rolled back by LaunchDarkly")
        else:
            message = REASON_MESSAGES.get(self.state.ld_reason or "", OPERATOR_MESSAGE)
            await self._set(phase=TIMEOUT, message=message)
        return True

    async def _watch(self) -> None:
        try:
            while True:
                try:
                    await asyncio.wait_for(self.wake.wait(), timeout=self.settings.poll_seconds)
                except TimeoutError:
                    pass
                self.wake.clear()
                try:
                    if await self.refresh():
                        break
                except LDApiError as exc:
                    log.warning("release refresh failed: %s", exc)
                    continue
                started = self.state.local_started or self.clock()
                over = self.clock() - started > self.settings.round_timeout_seconds
                if over and not self._timeout_requested:
                    await self.abort()
            await self._finish()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("round watcher failed")

    async def _finish(self) -> None:
        if self.state.phase in RESULT_PHASES:
            await self.sleep(self.settings.result_hold_seconds)
        await self._set(phase=RESETTING)
        await self.store.clear_failure()
        try:
            flag = await self._call(self.ld.get_flag, self.settings.ld_flag_key)
            rule = self.ld.find_rule(flag, self.settings.rule_description)
            if rule and (rule.get("variation") != 0 or rule.get("rollout")):
                await self._reset_rule(rule["_id"], self.ld.variation_ids(flag)["v1"])
        except LDApiError as exc:
            log.error("reset could not confirm the rule serves v1: %s", exc)
        await self.sleep(self.settings.cooldown_seconds)
        await self._set(phase=IDLE)

    async def _reset_rule(self, rule_id: str, v1_id: str) -> None:
        await self._call(
            self.ld.patch_flag,
            self.settings.ld_flag_key,
            [{"kind": "updateRuleVariationOrRollout", "ruleId": rule_id, "variationId": v1_id}],
            "Break the Release: rule back to v1",
        )
