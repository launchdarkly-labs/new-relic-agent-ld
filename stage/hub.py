"""Fan-out from the shop's Redis event stream to wall WebSockets, about ten times a second."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import redis.asyncio as aioredis
from fastapi import WebSocket

from stage.registry import RoundTracker, UserRegistry
from stage.rounds import RoundController

log = logging.getLogger("stage.hub")

EVENTS_CHANNEL = "shop:events"
TICK_SECONDS = 0.1
MAX_WALLS = 20


class WallHub:
    def __init__(
        self, registry: UserRegistry, tracker: RoundTracker, controller: RoundController
    ) -> None:
        self.registry = registry
        self.tracker = tracker
        self.controller = controller
        self.sockets: set[WebSocket] = set()
        self._changes: dict[int, int] = {}
        self.events_seen = 0

    def hello(self) -> dict[str, Any]:
        return {"t": "hello", "users": self.registry.snapshot(), "round": self.controller.public()}

    async def connect(self, ws: WebSocket) -> bool:
        if len(self.sockets) >= MAX_WALLS:
            await ws.close(code=1013)
            return False
        await ws.accept()
        await ws.send_text(json.dumps(self.hello(), separators=(",", ":")))
        self.sockets.add(ws)
        return True

    def disconnect(self, ws: WebSocket) -> None:
        self.sockets.discard(ws)

    def ingest(self, event: dict[str, Any]) -> None:
        self.events_seen += 1
        self.tracker.observe(event)
        changed = self.registry.observe(event)
        if changed:
            self._changes[changed[0]] = changed[1]

    def tick_message(self) -> dict[str, Any]:
        flat: list[int] = []
        for idx, state in self._changes.items():
            flat.append(idx)
            flat.append(state)
        self._changes = {}
        return {
            "t": "tick",
            "c": flat,
            "n": len(self.registry),
            "p": sorted(self.registry.phones),
            "round": self.controller.public(),
        }

    async def broadcast(self, message: dict[str, Any]) -> None:
        if not self.sockets:
            return
        text = json.dumps(message, separators=(",", ":"))
        dead: list[WebSocket] = []
        for ws in self.sockets:
            try:
                await ws.send_text(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.sockets.discard(ws)

    async def run_ticker(self) -> None:
        while True:
            await asyncio.sleep(TICK_SECONDS)
            await self.broadcast(self.tick_message())

    async def run_pump(self, client: aioredis.Redis) -> None:
        """Read shop events from Redis forever, reconnecting on failure."""
        while True:
            try:
                pubsub = client.pubsub()
                await pubsub.subscribe(EVENTS_CHANNEL)
                async for message in pubsub.listen():
                    if message.get("type") != "message":
                        continue
                    try:
                        self.ingest(json.loads(message["data"]))
                    except (ValueError, TypeError):
                        continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("event stream lost, retrying: %s", exc)
                await asyncio.sleep(1.0)
