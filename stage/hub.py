"""Fan-out from the shop's Redis event stream to wall WebSockets, about ten times a second."""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import redis.asyncio as aioredis
from fastapi import WebSocket

from stage.nr_api import NewRelicPanel
from stage.phones import Phones
from stage.registry import RoundTracker, UserRegistry
from stage.replay import Player, Recorder
from stage.rounds import RoundController

log = logging.getLogger("stage.hub")

EVENTS_CHANNEL = "shop:events"
TICK_SECONDS = 0.1
MAX_WALLS = 20
MAX_PHONE_SOCKETS = 400
PHONE_TICK_SECONDS = 1.0


class WallHub:
    def __init__(
        self,
        registry: UserRegistry,
        tracker: RoundTracker,
        controller: RoundController,
        phones: Phones,
        panel: NewRelicPanel | None = None,
        recorder: Recorder | None = None,
    ) -> None:
        self.registry = registry
        self.tracker = tracker
        self.controller = controller
        self.phones = phones
        self.panel = panel
        self.recorder = recorder
        self.player = Player(self.broadcast)
        self.sockets: set[WebSocket] = set()
        self.phone_sockets: set[WebSocket] = set()
        self._changes: dict[int, int] = {}
        self.last_variation: dict[str, str] = {}
        self.events_seen = 0

    def phone_rings(self) -> list[list[Any]]:
        """Dot index and nickname for each phone that is active and has a dot."""
        rings = []
        for key, nick in self.phones.active_nicknames().items():
            idx = self.registry.index.get(key)
            if idx is not None:
                rings.append([idx, nick])
        rings.sort()
        return rings

    @property
    def replaying(self) -> bool:
        return self.player.playing

    async def start_replay(self, recording: dict[str, Any]) -> None:
        self.player.start(recording, self._replay_done)

    async def stop_replay(self) -> None:
        await self.player.stop()

    async def _replay_done(self) -> None:
        """Back to live: every wall gets a fresh live snapshot, with no replay badge."""
        self._changes = {}
        await self.broadcast(self.hello())

    def phone_round(self) -> dict[str, Any]:
        """What a phone needs to know about the round. Phase comes from LaunchDarkly's status."""
        if self.replaying:
            # Phones are told plainly that the wall is showing a recording.
            return {"phase": "REPLAY", "message": ""}
        s = self.controller.state
        return {"phase": s.phase, "message": s.message}

    def hello(self) -> dict[str, Any]:
        if self.replaying:
            return self.player.hello()
        users = self.registry.snapshot()
        users["p"] = self.phone_rings()
        return {
            "t": "hello",
            "users": users,
            "round": self.controller.public(),
            "nr": self.panel.public() if self.panel else None,
            "replay": None,
        }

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
        if event.get("p") is True and isinstance(event.get("u"), str):
            self.last_variation[event["u"]] = str(event.get("v"))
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
            "p": self.phone_rings(),
            "round": self.controller.public(),
            "nr": self.panel.public() if self.panel else None,
            "replay": None,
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
            if self.replaying:
                continue  # the player owns the walls; live events keep accumulating
            message = self.tick_message()
            if self.recorder is not None:
                self.recorder.observe(message, self.hello)
            await self.broadcast(message)

    async def connect_phone(self, ws: WebSocket) -> bool:
        if len(self.phone_sockets) >= MAX_PHONE_SOCKETS:
            await ws.close(code=1013)
            return False
        await ws.accept()
        await ws.send_text(json.dumps({"round": self.phone_round()}, separators=(",", ":")))
        self.phone_sockets.add(ws)
        return True

    async def run_phone_ticker(self) -> None:
        """Tell phones about the round once a second. Small messages for poor connections."""
        while True:
            await asyncio.sleep(PHONE_TICK_SECONDS)
            if not self.phone_sockets:
                continue
            text = json.dumps({"round": self.phone_round()}, separators=(",", ":"))
            dead: list[WebSocket] = []
            for ws in self.phone_sockets:
                try:
                    await ws.send_text(text)
                except Exception:
                    dead.append(ws)
            for ws in dead:
                self.phone_sockets.discard(ws)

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
