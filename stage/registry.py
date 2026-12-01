"""Who is on the wall, and what their last request looked like.

Fed only by the shop's Redis event stream. Each user key gets a stable index, so its dot keeps
its place on the wall for as long as stage runs.
"""

from __future__ import annotations

from typing import Any

# Dot states. The wall maps these to colors.
V1_OK = 0  # current version: gray
V2_OK = 1  # new version, healthy: lime
SLOW = 2  # slow response: orange
ERROR = 3  # error response: pink


def dot_state(event: dict[str, Any]) -> int:
    outcome = event.get("o")
    if outcome == "error":
        return ERROR
    if outcome == "slow":
        return SLOW
    return V2_OK if event.get("v") == "v2" else V1_OK


class UserRegistry:
    def __init__(self, max_users: int = 6000) -> None:
        self.max_users = max_users
        self.index: dict[str, int] = {}
        self.states = bytearray()
        self.phones: set[int] = set()

    def __len__(self) -> int:
        return len(self.states)

    def observe(self, event: dict[str, Any]) -> tuple[int, int] | None:
        """Record an event. Returns (index, state) when the dot changed, else None."""
        key = event.get("u")
        if not isinstance(key, str):
            return None
        state = dot_state(event)
        idx = self.index.get(key)
        if idx is None:
            if len(self.states) >= self.max_users:
                return None
            idx = len(self.states)
            self.index[key] = idx
            self.states.append(state)
            if event.get("p") is True:
                self.phones.add(idx)
            return idx, state
        if self.states[idx] == state:
            return None
        self.states[idx] = state
        return idx, state

    def snapshot(self) -> dict[str, Any]:
        return {"n": len(self.states), "s": self.states.decode("latin-1"), "p": sorted(self.phones)}


class RoundTracker:
    """Counts users for the round's score, from the same event stream as the dots."""

    def __init__(self) -> None:
        self.active: set[str] = set()
        self.affected: set[str] = set()
        self.on_v2: set[str] = set()
        self.running = False

    def begin(self) -> None:
        self.active.clear()
        self.affected.clear()
        self.on_v2.clear()
        self.running = True

    def end(self) -> None:
        self.running = False

    def observe(self, event: dict[str, Any]) -> None:
        if not self.running:
            return
        key = event.get("u")
        if not isinstance(key, str):
            return
        self.active.add(key)
        if event.get("v") == "v2":
            self.on_v2.add(key)
            if event.get("o") in ("error", "slow"):
                self.affected.add(key)

    def counts(self) -> dict[str, int]:
        affected = len(self.affected)
        active = len(self.active)
        return {
            "active": active,
            "affected": affected,
            "protected": max(0, active - affected),
            "on_v2": len(self.on_v2),
        }
