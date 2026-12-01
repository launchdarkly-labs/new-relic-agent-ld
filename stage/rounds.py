"""The round: one guarded release from an attendee's choice to LaunchDarkly's verdict.

    IDLE -> ARMED -> ROLLING -> CAUGHT | SHIPPED | TIMEOUT -> RESETTING -> IDLE

stage starts and stops the release through the LaunchDarkly REST API and reads its status
back. A rollback is shown only when LaunchDarkly reports one (CLAUDE.md rule 5): the CAUGHT
phase is entered only on status ``reverted`` with reason ``reverted_regression_detected``, and
the round time is LaunchDarkly's ``endedAt`` minus ``startedAt``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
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
ARMED = "ARMED"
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

LEADERBOARD_SIZE = 50
LEADERBOARD_SHOWN = 5
# Three-letter entries we will not put on a conference wall.
BLOCKED_INITIALS = frozenset(
    "ASS FUK FUC FCK FUQ FUX SEX CUM JIZ TIT FAG NIG NGR KKK DIK DIC DIX COK COC CNT KNT "
    "NAZ SUK SUC PIS POO WTF STD KYS DIE GOD".split()
)
_INITIALS_RE = re.compile(r"^[A-Z]{3}$")


class RoundBusy(RuntimeError):
    pass


class RoundError(RuntimeError):
    def __init__(self, message: str, detail: Any = None) -> None:
        super().__init__(message)
        self.detail = detail


def clean_initials(raw: Any) -> str:
    """Three letters, A to Z, not on the blocklist. Raises RoundError otherwise."""
    if not isinstance(raw, str):
        raise RoundError("Initials must be three letters")
    initials = raw.strip().upper()
    if not _INITIALS_RE.fullmatch(initials):
        raise RoundError("Initials must be three letters, A to Z")
    if initials in BLOCKED_INITIALS:
        raise RoundError("Pick different initials")
    return initials


def leaderboard_sort_key(entry: dict[str, Any]) -> tuple[int, int]:
    """Most users affected first. Ties go to the release that survived longer."""
    return (-int(entry.get("affected", 0)), -int(entry.get("time_ms", 0)))


class Store(Protocol):
    async def load_round(self) -> str | None: ...
    async def save_round(self, payload: str) -> None: ...
    async def set_failure(self, mode: FailureMode) -> None: ...
    async def clear_failure(self) -> None: ...
    async def load_leaderboard(self) -> str | None: ...
    async def save_leaderboard(self, payload: str) -> None: ...


@dataclass
class RoundState:
    phase: str = IDLE
    round_id: str = ""
    failure: str = "none"
    severity: int = 0
    initials: str = ""
    armed_until: float | None = None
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
        self.leaderboard: list[dict[str, Any]] = []
        self.rounds_finished = 0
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
        if self.state.phase in (ROLLING, *RESULT_PHASES):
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
                        "initials": self.state.initials,
                        "ld_status": self.state.ld_status,
                        "ld_reason": self.state.ld_reason,
                        "final_ms": self.state.final_ms,
                        "message": self.state.message,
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
        countdown_ms = 0
        if s.phase == ARMED and s.armed_until is not None:
            countdown_ms = max(0, int((s.armed_until - self.clock()) * 1000))
        return {
            "phase": s.phase,
            "round_id": s.round_id,
            "failure": s.failure,
            "severity": s.severity,
            "initials": s.initials,
            "countdown_ms": countdown_ms,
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
            "leaderboard": self.leaderboard[:LEADERBOARD_SHOWN],
        }

    @staticmethod
    def _validate(failure: str, severity: int) -> int:
        if failure not in KINDS:
            raise RoundError(f"Unknown failure mode {failure!r}")
        if failure == "none":
            return 0
        if severity not in (1, 2, 3):
            raise RoundError("Severity must be 1, 2, or 3")
        return severity

    # -- lifecycle -------------------------------------------------------------------------

    async def load(self) -> None:
        """Restore state after a restart and pick the round back up."""
        try:
            self.leaderboard = json.loads(await self.store.load_leaderboard() or "[]")
        except ValueError:
            self.leaderboard = []
        self.state = RoundState.from_json(await self.store.load_round())
        if self.state.phase == ROLLING and self.state.release_id:
            self.tracker.begin()
            self._task = asyncio.create_task(self._watch())
        elif self.state.phase in RESULT_PHASES or self.state.phase == RESETTING:
            self._task = asyncio.create_task(self._finish())
        elif self.state.phase == ARMED:
            # The countdown did not survive the restart. The attendee picks again.
            await self._set(phase=IDLE, message="")
        if self.state.phase == IDLE:
            self._task = asyncio.create_task(self._recover_idle())

    async def _recover_idle(self) -> None:
        """Startup with no round in progress: make sure nothing was left behind.

        If stage lost its state while a release was running, LaunchDarkly would still be rolling
        out and the failure mode would still be set, with nobody watching. Stop both.
        """
        try:
            async with self._lock:
                if self.state.phase != IDLE:
                    return
                await self.store.clear_failure()
                stopped = await self._clean_flag("Stopped at startup: no round was in progress")
                if stopped:
                    log.warning("stopped a release left running from before the restart")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("startup cleanup could not reach LaunchDarkly: %s", exc)

    async def _clean_flag(self, comment: str) -> bool:
        """Stop any active release and put the rule on v1. Returns True if a release was stopped."""
        flag_key = self.settings.ld_flag_key
        active = await self._call(self.ld.active_release, flag_key)
        if active:
            await self._call(self.ld.stop_release, flag_key, active["id"], ROLL_BACK, comment)
        await self._confirm_rule_on_v1()
        return bool(active)

    async def ensure_alive(self) -> None:
        """Watchdog. If a round is in flight but nothing is driving it, pick it back up."""
        task = self._task
        if task is not None and not task.done():
            return
        async with self._lock:
            task = self._task
            if task is not None and not task.done():
                return
            phase = self.state.phase
            if phase == ROLLING and self.state.release_id:
                log.warning("watchdog: restarting the release watcher")
                self.tracker.running = True
                self._task = asyncio.create_task(self._watch())
            elif phase in RESULT_PHASES or phase == RESETTING:
                log.warning("watchdog: finishing a round stuck in %s", phase)
                self._task = asyncio.create_task(self._finish())
            elif phase == ARMED:
                log.warning("watchdog: clearing a countdown that never started a release")
                await self._set(phase=IDLE, armed_until=None, message="")

    async def run_watchdog(self, interval: float = 5.0) -> None:
        while True:
            await self.sleep(interval)
            try:
                await self.ensure_alive()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("watchdog failed")

    async def arm(self, failure: str, severity: int, initials: str) -> RoundState:
        """An attendee has chosen. Show the countdown, then start the release."""
        severity = self._validate(failure, severity)
        initials = clean_initials(initials)
        async with self._lock:
            if self.state.phase != IDLE:
                raise RoundBusy(f"a round is in phase {self.state.phase}")
            self.state = RoundState(round_id=uuid.uuid4().hex[:8])
            await self._set(
                phase=ARMED,
                failure=failure,
                severity=severity,
                initials=initials,
                armed_until=self.clock() + self.settings.arm_countdown_seconds,
                message="",
            )
            self._task = asyncio.create_task(self._armed())
            return self.state

    async def _armed(self) -> None:
        try:
            await self.sleep(self.settings.arm_countdown_seconds)
            async with self._lock:
                if self.state.phase != ARMED:
                    return
                try:
                    await self._begin()
                except (RoundError, LDApiError) as exc:
                    detail = getattr(exc, "detail", None) or getattr(exc, "body", None)
                    log.error("round did not start: %s %s", exc, detail)
                    await self.store.clear_failure()
                    await self._set(phase=IDLE, message="LaunchDarkly did not start the release")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("armed countdown failed")
            await self._set(phase=IDLE, message="The round could not start")

    async def start(self, failure: str, severity: int, initials: str = "") -> RoundState:
        """Start a round with no countdown. Used by ``make round`` and tests."""
        severity = self._validate(failure, severity)
        initials = clean_initials(initials) if initials else ""
        async with self._lock:
            if self.state.phase != IDLE:
                raise RoundBusy(f"a round is in phase {self.state.phase}")
            self.state = RoundState(
                round_id=uuid.uuid4().hex[:8], failure=failure, severity=severity, initials=initials
            )
            await self._begin()
            return self.state

    async def _begin(self) -> None:
        """Set the failure mode and start the guarded release. Caller holds the lock."""
        failure, severity = self.state.failure, self.state.severity
        flag_key = self.settings.ld_flag_key
        flag = await self._call(self.ld.get_flag, flag_key)
        ids = self.ld.variation_ids(flag)
        rule = self.ld.find_rule(flag, self.settings.rule_description)
        if rule is None:
            raise RoundError("rollout rule is missing; run scripts/setup_ld.py")
        active = await self._call(self.ld.active_release, flag_key)
        if active:
            # A leftover from a round that ended without LaunchDarkly's confirmation.
            log.warning("stopping a leftover release before starting the round")
            await self._call(
                self.ld.stop_release, flag_key, active["id"], ROLL_BACK, "Leftover release stopped"
            )
            flag = await self._call(self.ld.get_flag, flag_key)
            rule = self.ld.find_rule(flag, self.settings.rule_description)
        if rule.get("variation") != 0 or rule.get("rollout"):
            await self._reset_rule(rule["_id"], ids["v1"])

        if failure == "none":
            await self.store.clear_failure()
        else:
            await self.store.set_failure(FailureMode(kind=failure, severity=severity))

        steps = percent_steps(self.settings.round_steps)
        who = f" by {self.state.initials}" if self.state.initials else ""
        body = self.ld.guarded_release_body(
            original_variation_id=ids["v1"],
            target_variation_id=ids["v2"],
            rule_id=rule["_id"],
            steps=steps,
            metric_keys=self.settings.metric_keys,
            comment=f"Break the Release round{who}: {failure} severity {severity}",
        )
        try:
            release = await self._call(self.ld.start_release, flag_key, body)
        except LDApiError as exc:
            await self.store.clear_failure()
            raise RoundError("LaunchDarkly did not start the release", exc.body) from exc

        self.tracker.begin()
        self._timeout_requested = False
        await self._set(
            phase=ROLLING,
            release_id=release["id"],
            step_count=len(steps),
            local_started=self.clock(),
            armed_until=None,
            message="",
        )
        self._apply(release)
        await self._set()
        self._task = asyncio.create_task(self._watch())

    async def abort(self) -> None:
        """Operator stop. Cancels a countdown, or has LaunchDarkly revert a running release."""
        if self.state.phase == ARMED:
            async with self._lock:
                if self.state.phase == ARMED:
                    await self._set(phase=IDLE, armed_until=None, message="Round cancelled")
            return
        if self.state.phase != ROLLING or not self.state.release_id:
            return
        await self._call(
            self.ld.stop_release,
            self.settings.ld_flag_key,
            self.state.release_id,
            ROLL_BACK,
            OPERATOR_MESSAGE,
        )
        self._timeout_requested = True
        self.wake.set()

    async def reset(self) -> None:
        """Operator reset. Stop whatever is running and return to IDLE with a clean flag."""
        task = self._task
        if task and not task.done() and task is not asyncio.current_task():
            task.cancel()
        self.tracker.end()
        async with self._lock:
            flag_key = self.settings.ld_flag_key
            await self.store.clear_failure()
            try:
                active = await self._call(self.ld.active_release, flag_key)
                if active:
                    await self._call(
                        self.ld.stop_release, flag_key, active["id"], ROLL_BACK, "Operator reset"
                    )
                await self._confirm_rule_on_v1()
            except LDApiError as exc:
                log.error("operator reset could not clean the flag: %s", exc)
            self.state = RoundState()
            await self._set(phase=IDLE, message="Reset by operator")
            log.info("operator reset", extra={"extra_fields": {"phase": IDLE}})

    async def clear_leaderboard(self) -> None:
        self.leaderboard = []
        await self.store.save_leaderboard("[]")
        log.info("leaderboard cleared", extra={"extra_fields": {"entries": 0}})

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
            await self._record_score()
        else:
            message = REASON_MESSAGES.get(self.state.ld_reason or "", OPERATOR_MESSAGE)
            await self._set(phase=TIMEOUT, message=message)
        return True

    async def _record_score(self) -> None:
        """Add a caught round to the leaderboard. Only rounds LaunchDarkly rolled back count."""
        s = self.state
        if not s.initials or s.final_ms is None:
            return
        entry = {
            "initials": s.initials,
            "failure": s.failure,
            "severity": s.severity,
            "time_ms": s.final_ms,
            "affected": int(s.counts.get("affected", 0)),
            "protected": int(s.counts.get("protected", 0)),
            "round_id": s.round_id,
        }
        self.leaderboard.append(entry)
        self.leaderboard.sort(key=leaderboard_sort_key)
        del self.leaderboard[LEADERBOARD_SIZE:]
        await self.store.save_leaderboard(json.dumps(self.leaderboard))
        log.info("leaderboard entry", extra={"extra_fields": entry})

    async def _watch(self) -> None:
        """Follow the release until LaunchDarkly reports an outcome. Never gives up silently."""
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
                except Exception as exc:
                    log.warning("release refresh failed: %s", exc)
                started = self.state.local_started or self.clock()
                elapsed = self.clock() - started
                limit = self.settings.round_timeout_seconds
                if elapsed > limit and not self._timeout_requested:
                    try:
                        await self.abort()
                    except Exception as exc:
                        log.warning("could not stop the release at the time limit: %s", exc)
                if elapsed > limit + self.settings.unreachable_grace_seconds:
                    # LaunchDarkly has confirmed nothing. End the round here without claiming a
                    # rollback, and clear the failure mode so nobody is still being hurt.
                    self.tracker.end()
                    await self._set(
                        phase=TIMEOUT, message="Round ended. LaunchDarkly did not answer."
                    )
                    break
            await self._finish()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("round watcher failed; the watchdog will pick the round back up")

    async def _finish(self) -> None:
        """Hold the result, then clean up. Always ends in IDLE."""
        try:
            if self.state.phase in RESULT_PHASES:
                await self.sleep(self.settings.result_hold_seconds)
            await self._set(phase=RESETTING)
            await self.store.clear_failure()
            try:
                await self._clean_flag("Round cleanup")
            except Exception as exc:
                log.error("reset could not confirm the flag is clean: %s", exc)
            await self.sleep(self.settings.cooldown_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("round cleanup hit an error")
        self.rounds_finished += 1
        await self._set(phase=IDLE, message="")

    async def _confirm_rule_on_v1(self) -> None:
        flag = await self._call(self.ld.get_flag, self.settings.ld_flag_key)
        rule = self.ld.find_rule(flag, self.settings.rule_description)
        if rule and (rule.get("variation") != 0 or rule.get("rollout")):
            await self._reset_rule(rule["_id"], self.ld.variation_ids(flag)["v1"])

    async def _reset_rule(self, rule_id: str, v1_id: str) -> None:
        await self._call(
            self.ld.patch_flag,
            self.settings.ld_flag_key,
            [{"kind": "updateRuleVariationOrRollout", "ruleId": rule_id, "variationId": v1_id}],
            "Break the Release: rule back to v1",
        )
