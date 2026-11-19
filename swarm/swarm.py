"""Synthetic traffic for the shop. A stable pool of user keys at a fixed request rate."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import time
from collections import Counter

import httpx


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name, default))


def env_float(name: str, default: float) -> float:
    return float(os.environ.get(name, default))


class Swarm:
    def __init__(
        self,
        shop_url: str,
        users: int,
        rps: float,
        concurrency: int,
        stats_every: float = 10.0,
    ) -> None:
        self.shop_url = shop_url.rstrip("/")
        self.keys = [f"swarm-{i:05d}" for i in range(users)]
        self.rps = rps
        self.sem = asyncio.Semaphore(concurrency)
        self.stats_every = stats_every
        self.counts: Counter[str] = Counter()
        self.durations: list[float] = []
        self.stop = asyncio.Event()

    def log(self, msg: str, **fields: object) -> None:
        print(json.dumps({"ts": round(time.time(), 3), "msg": msg, **fields}), flush=True)

    async def one(self, client: httpx.AsyncClient, user_key: str) -> None:
        async with self.sem:
            started = time.perf_counter()
            try:
                resp = await client.post(
                    f"{self.shop_url}/api/checkout",
                    json={"user": user_key, "phone": False},
                    timeout=10.0,
                )
                variation = "?"
                try:
                    variation = resp.json().get("variation", "?")
                except ValueError:
                    pass
                self.counts[f"{variation}:{resp.status_code}"] += 1
            except httpx.HTTPError as exc:
                self.counts[f"net:{type(exc).__name__}"] += 1
            finally:
                self.durations.append(time.perf_counter() - started)

    async def report(self) -> None:
        while not self.stop.is_set():
            await asyncio.sleep(self.stats_every)
            total = sum(self.counts.values())
            durs = sorted(self.durations)
            p95 = durs[int(len(durs) * 0.95)] * 1000 if durs else 0.0
            self.log(
                "swarm stats",
                window_s=self.stats_every,
                requests=total,
                rps=round(total / self.stats_every, 1),
                p95_ms=round(p95, 1),
                by_outcome=dict(self.counts),
            )
            self.counts.clear()
            self.durations.clear()

    async def run(self) -> None:
        interval = 1.0 / self.rps
        self.log("swarm start", users=len(self.keys), rps=self.rps, shop=self.shop_url)
        limits = httpx.Limits(max_connections=self.sem._value + 8)
        async with httpx.AsyncClient(limits=limits) as client:
            reporter = asyncio.create_task(self.report())
            i = 0
            next_at = time.perf_counter()
            tasks: set[asyncio.Task[None]] = set()
            while not self.stop.is_set():
                key = self.keys[i % len(self.keys)]
                i += 1
                task = asyncio.create_task(self.one(client, key))
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                next_at += interval
                delay = next_at - time.perf_counter()
                if delay > 0:
                    await asyncio.sleep(delay)
                elif delay < -2.0:
                    next_at = time.perf_counter()  # fell behind, reset the schedule
            reporter.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)


def main() -> None:
    swarm = Swarm(
        shop_url=os.environ.get("SHOP_URL", "http://localhost:8080"),
        users=env_int("SWARM_USERS", 3000),
        rps=env_float("SWARM_RPS", 150.0),
        concurrency=env_int("SWARM_CONCURRENCY", 64),
    )
    loop = asyncio.new_event_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, swarm.stop.set)
    try:
        loop.run_until_complete(swarm.run())
    finally:
        loop.close()
    sys.exit(0)


if __name__ == "__main__":
    main()
