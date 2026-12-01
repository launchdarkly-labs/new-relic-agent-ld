"""Soak test: rounds back to back for hours, with phones playing and stage restarted mid-round.

A round is "stuck" if it does not reach a result, or does not return to IDLE, inside its
deadline. After every round the script checks that stage is IDLE, the failure mode is gone,
LaunchDarkly has no active release, and the rollout rule serves v1. The test passes when no
round was stuck and every cleanup check passed.

  make soak             # four hours
  make soak HOURS=0.25  # a quick run
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import statistics
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

from common import ld_from_env
from sim_phones import phone
from ten_rounds import Stage, cleanup_ok, initials_for, result_or_back_to_idle

RUNS_DIR = Path(__file__).resolve().parent.parent / "docs" / "soak-runs"
BAD = ["latency", "5xx", "error"]


def pick_round(rng: random.Random) -> tuple[str, int]:
    if rng.random() < 0.15:
        return "none", 0
    return rng.choice(BAD), rng.randint(1, 3)


def memory() -> dict[str, str]:
    """Container memory, to spot a leak over hours."""
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}"],
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    mem = {}
    for line in out.splitlines():
        name, _, usage = line.partition(" ")
        for service in ("stage", "shop", "redis", "swarm", "caddy"):
            if f"-{service}-" in name:
                mem[service] = usage.split(" / ")[0]
    return mem


def run_phones(base: str, count: int, stop_at: float, out: list[dict]) -> threading.Thread:
    def target() -> None:
        async def go() -> None:
            await asyncio.gather(*(phone(base, i, stop_at, out) for i in range(count)))

        asyncio.run(go())

    thread = threading.Thread(target=target, name="phones", daemon=True)
    thread.start()
    return thread


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--hours", type=float, default=float(os.environ.get("HOURS", "4")))
    p.add_argument("--stage", default=os.environ.get("STAGE_URL", "http://127.0.0.1:8000"))
    p.add_argument("--base", default=os.environ.get("SIM_BASE_URL", "https://localhost"))
    p.add_argument("--phones", type=int, default=10)
    p.add_argument(
        "--restart-every",
        type=int,
        default=20,
        help="restart stage mid-round every N rounds; 0 to disable",
    )
    p.add_argument("--seed", type=int, default=6)
    args = p.parse_args()
    logging.disable(logging.CRITICAL)

    rng = random.Random(args.seed)
    stage, ld = Stage(args.stage), ld_from_env()
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = RUNS_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-soak.jsonl"
    started = time.time()
    stop_at = started + args.hours * 3600
    phone_records: list[dict] = []
    phones_thread = (
        run_phones(args.base, args.phones, stop_at, phone_records) if args.phones else None
    )

    def emit(row: dict) -> None:
        with log_path.open("a") as fh:
            fh.write(json.dumps(row) + "\n")
        print(json.dumps(row), flush=True)

    stage.wait(lambda s: s["round"]["phase"] == "IDLE", 180)
    emit({"event": "start", "hours": args.hours, "phones": args.phones, "memory": memory()})
    rows: list[dict] = []
    n = 0
    while time.time() < stop_at - 60:
        n += 1
        failure, severity = pick_round(rng)
        expected = "SHIPPED" if failure == "none" else "CAUGHT"
        restart = bool(args.restart_every) and n % args.restart_every == 0
        row: dict = {"round": n, "failure": failure, "severity": severity, "restart": restart}
        seen: list[str] = []
        try:
            r = stage.post(
                "/admin/round/arm",
                {"failure": failure, "severity": severity, "initials": initials_for(n)},
            )
            if r.status_code != 201:
                raise RuntimeError(f"arm returned {r.status_code}: {r.text[:200]}")
            if restart:
                stage.wait(lambda s: s["round"]["phase"] == "ROLLING", 60, seen)
                time.sleep(8)
                subprocess.run(
                    ["docker", "compose", "restart", "stage"], capture_output=True, timeout=120
                )
                stage.wait(lambda s: True, 120)  # stage answers again
                row["phase_after_restart"] = stage.state()["round"]["phase"]
            final = stage.wait(result_or_back_to_idle(seen), 480, seen)["round"]
            stage.wait(lambda s: s["round"]["phase"] == "IDLE", 150, seen)
            checks = cleanup_ok(stage, ld)
            row.update(
                {
                    "result": final["phase"],
                    "seconds": round((final.get("final_ms") or 0) / 1000, 1),
                    "regressed": final.get("regressed_metric"),
                    "affected": final["counts"].get("affected"),
                    "expected": final["phase"] == expected,
                    "cleanup_ok": checks["ok"],
                    "stuck": False,
                }
            )
            if not checks["ok"]:
                row["cleanup"] = checks
        except Exception as exc:  # a stuck round, or stage not answering
            row.update(
                {"stuck": True, "error": f"{type(exc).__name__}: {exc}"[:300], "phases": seen}
            )
            try:
                stage.post("/admin/round/reset")
                stage.wait(lambda s: s["round"]["phase"] == "IDLE", 120)
            except Exception as reset_exc:
                row["reset_error"] = str(reset_exc)[:200]
        if n % 10 == 0:
            row["memory"] = memory()
            try:
                state = stage.state()
                row["stage"] = {
                    k: state.get(k) for k in ("users", "events_seen", "phones_active", "walls")
                }
            except Exception:
                pass
        rows.append(row)
        emit(row)

    if phones_thread:
        phones_thread.join(timeout=30)
    done = [r for r in rows if not r.get("stuck")]
    caught = [r["seconds"] for r in done if r.get("result") == "CAUGHT" and r.get("seconds")]
    phone_errors: Counter = Counter()
    for rec in phone_records:
        phone_errors.update(rec["errors"])
    summary = {
        "event": "summary",
        "hours": round((time.time() - started) / 3600, 2),
        "rounds": len(rows),
        "stuck": sum(1 for r in rows if r.get("stuck")),
        "cleanup_failures": sum(1 for r in done if not r.get("cleanup_ok")),
        "unexpected_results": sum(1 for r in done if not r.get("expected")),
        "results": dict(Counter(r.get("result", "STUCK") for r in rows)),
        "restarts_mid_round": sum(1 for r in rows if r.get("restart")),
        "catch_seconds": (
            {"min": min(caught), "median": statistics.median(caught), "max": max(caught)}
            if caught
            else None
        ),
        "phones": {
            "joined": sum(1 for r in phone_records if r["joined"]),
            "orders_answered": sum(len(r["seen"]) for r in phone_records),
            "errors": dict(phone_errors),
        },
        "memory_end": memory(),
        "log": str(log_path.relative_to(RUNS_DIR.parent.parent)),
    }
    emit(summary)
    return 0 if summary["stuck"] == 0 and summary["cleanup_failures"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
