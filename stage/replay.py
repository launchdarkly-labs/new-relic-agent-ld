"""Replay mode: record a real round, play it back on demand. The bad-wifi fallback.

CLAUDE.md rule 5: replay always shows a "Recorded run" badge. Every message sent during a
replay carries a ``replay`` object, the wall shows the badge whenever that object is present,
and live messages carry ``replay: null``. A replay never touches LaunchDarkly, shop, or the
leaderboard.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

log = logging.getLogger("stage.replay")

MAX_FRAMES = 9000  # fifteen minutes at ten frames a second
RESULT_PHASES = ("CAUGHT", "SHIPPED", "TIMEOUT")


class Recorder:
    """Writes each real round's wall messages to a file as the round finishes."""

    def __init__(self, directory: Path | str, keep: int = 12) -> None:
        self.directory = Path(directory)
        self.keep = keep
        self._current: dict[str, Any] | None = None

    def observe(self, message: dict[str, Any], hello: Callable[[], dict[str, Any]]) -> None:
        """Feed one live tick. Starts when a round begins and saves when it is back to IDLE."""
        round_state = message.get("round") or {}
        phase = round_state.get("phase")
        cur = self._current
        if cur is None:
            if phase not in ("ARMED", "ROLLING"):
                return
            cur = self._current = {
                "t0": time.monotonic(),
                "recorded_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "hello": hello(),
                "frames": [],
                "meta": {},
            }
        cur["frames"].append([int((time.monotonic() - cur["t0"]) * 1000), message])
        if phase in RESULT_PHASES:
            cur["meta"] = {
                "round_id": round_state.get("round_id"),
                "result": phase,
                "failure": round_state.get("failure"),
                "severity": round_state.get("severity"),
                "initials": round_state.get("initials"),
                "seconds": round((round_state.get("final_ms") or 0) / 1000, 1),
                "regressed_metric": round_state.get("regressed_metric"),
            }
        if len(cur["frames"]) > MAX_FRAMES:
            log.warning("recording dropped: round ran too long to record")
            self._current = None
            return
        if phase == "IDLE":
            self._current = None
            if cur["meta"].get("result"):
                self._save(cur)

    def _save(self, cur: dict[str, Any]) -> None:
        meta = {**cur["meta"], "recorded_at": cur["recorded_at"]}
        meta["id"] = (
            f"{cur['recorded_at'].replace(':', '').replace('-', '')[:15]}-{meta['round_id']}"
        )
        meta["duration_ms"] = cur["frames"][-1][0]
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / f"{meta['id']}.json"
            path.write_text(
                json.dumps(
                    {"meta": meta, "hello": cur["hello"], "frames": cur["frames"]},
                    separators=(",", ":"),
                )
            )
            log.info("round recorded", extra={"extra_fields": meta})
            for old in sorted(self.directory.glob("*.json"))[: -self.keep]:
                old.unlink(missing_ok=True)
        except OSError as exc:
            log.error("could not save the recording: %s", exc)

    def list(self) -> list[dict[str, Any]]:
        """Recordings, newest first. Only the metadata is read."""
        out = []
        for path in sorted(self.directory.glob("*.json"), reverse=True):
            try:
                out.append(json.loads(path.read_text())["meta"])
            except (OSError, ValueError, KeyError):
                continue
        return out

    def load(self, recording_id: str | None = None, *, prefer: str = "CAUGHT") -> dict | None:
        """Load one recording. With no id: the newest caught round, else the newest of any kind."""
        metas = self.list()
        if not metas:
            return None
        if recording_id:
            chosen = next((m for m in metas if m["id"] == recording_id), None)
        else:
            chosen = next((m for m in metas if m.get("result") == prefer), metas[0])
        if chosen is None:
            return None
        try:
            return json.loads((self.directory / f"{chosen['id']}.json").read_text())
        except (OSError, ValueError):
            return None


class Player:
    """Plays a recording to the walls on its original timing."""

    def __init__(self, broadcast: Callable[[dict[str, Any]], Awaitable[None]]) -> None:
        self._broadcast = broadcast
        self.active: dict[str, Any] | None = None  # the recording's meta while playing
        self._states = bytearray()
        self._phones: list[Any] = []
        self._last_round: dict[str, Any] = {}
        self._last_nr: Any = None
        self._task: asyncio.Task[None] | None = None

    @property
    def playing(self) -> bool:
        return self.active is not None

    def badge(self) -> dict[str, Any] | None:
        if self.active is None:
            return None
        return {"recorded_at": self.active.get("recorded_at"), "id": self.active.get("id")}

    def hello(self) -> dict[str, Any]:
        """What a wall that connects mid-replay needs: the replay's dots so far, and the badge."""
        return {
            "t": "hello",
            "users": {
                "n": len(self._states),
                "s": self._states.decode("latin-1"),
                "p": self._phones,
            },
            "round": self._last_round,
            "nr": self._last_nr,
            "replay": self.badge(),
        }

    def start(self, recording: dict[str, Any], on_done: Callable[[], Awaitable[None]]) -> None:
        self.active = recording["meta"]
        users = recording["hello"].get("users", {})
        self._states = bytearray(users.get("s", ""), "latin-1")
        self._phones = users.get("p", [])
        self._last_round = recording["hello"].get("round", {})
        self._last_nr = recording["hello"].get("nr")
        self._task = asyncio.create_task(self._run(recording, on_done))
        log.info("replay started", extra={"extra_fields": self.active})

    async def _run(self, recording: dict[str, Any], on_done: Callable[[], Awaitable[None]]) -> None:
        try:
            await self._broadcast(self.hello())
            started = time.monotonic()
            for at_ms, message in recording["frames"]:
                delay = at_ms / 1000 - (time.monotonic() - started)
                if delay > 0:
                    await asyncio.sleep(delay)
                self._apply(message)
                await self._broadcast({**message, "replay": self.badge()})
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("replay failed")
        finally:
            log.info("replay ended", extra={"extra_fields": self.active or {}})
            self.active = None
            await on_done()

    def _apply(self, message: dict[str, Any]) -> None:
        count = message.get("n", len(self._states))
        if count > len(self._states):
            self._states.extend(b"\x00" * (count - len(self._states)))
        changes = message.get("c") or []
        for i in range(0, len(changes), 2):
            if changes[i] < len(self._states):
                self._states[changes[i]] = changes[i + 1]
        self._phones = message.get("p", self._phones)
        self._last_round = message.get("round", self._last_round)
        self._last_nr = message.get("nr", self._last_nr)

    async def stop(self) -> None:
        task = self._task
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
