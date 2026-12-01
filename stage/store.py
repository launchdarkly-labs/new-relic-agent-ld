"""Redis-backed storage for the round state and the failure mode."""

from __future__ import annotations

import redis.asyncio as aioredis

from shop.failure import FAILURE_KEY, FailureMode

ROUND_KEY = "stage:round"
PHONE_PREFIX = "stage:phone:"
LEADERBOARD_KEY = "stage:leaderboard"


class RedisStore:
    def __init__(self, client: aioredis.Redis) -> None:
        self._r = client

    async def load_round(self) -> str | None:
        raw = await self._r.get(ROUND_KEY)
        return raw.decode() if isinstance(raw, bytes) else raw

    async def save_round(self, payload: str) -> None:
        await self._r.set(ROUND_KEY, payload)

    async def set_failure(self, mode: FailureMode) -> None:
        await self._r.set(FAILURE_KEY, mode.to_json())

    async def clear_failure(self) -> None:
        await self._r.delete(FAILURE_KEY)

    async def load_leaderboard(self) -> str | None:
        raw = await self._r.get(LEADERBOARD_KEY)
        return raw.decode() if isinstance(raw, bytes) else raw

    async def save_leaderboard(self, payload: str) -> None:
        await self._r.set(LEADERBOARD_KEY, payload)

    async def failure_active(self) -> bool:
        return bool(await self._r.exists(FAILURE_KEY))

    async def load_phone(self, token: str) -> str | None:
        raw = await self._r.get(PHONE_PREFIX + token)
        return raw.decode() if isinstance(raw, bytes) else raw

    async def save_phone(self, token: str, payload: str, ttl: int) -> None:
        await self._r.set(PHONE_PREFIX + token, payload, ex=ttl)


class MemoryStore:
    """In-memory stand-in for tests."""

    def __init__(self) -> None:
        self.round: str | None = None
        self.failure: FailureMode | None = None
        self.failure_history: list[str] = []
        self.phones: dict[str, str] = {}
        self.leaderboard: str | None = None

    async def load_round(self) -> str | None:
        return self.round

    async def save_round(self, payload: str) -> None:
        self.round = payload

    async def set_failure(self, mode: FailureMode) -> None:
        self.failure = mode
        self.failure_history.append(f"set:{mode.kind}:{mode.severity}")

    async def clear_failure(self) -> None:
        self.failure = None
        self.failure_history.append("clear")

    async def load_phone(self, token: str) -> str | None:
        return self.phones.get(token)

    async def save_phone(self, token: str, payload: str, ttl: int) -> None:
        self.phones[token] = payload

    async def load_leaderboard(self) -> str | None:
        return self.leaderboard

    async def save_leaderboard(self, payload: str) -> None:
        self.leaderboard = payload

    async def failure_active(self) -> bool:
        return self.failure is not None
