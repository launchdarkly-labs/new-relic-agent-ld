"""Milestone 4 acceptance: rounds back to back with no manual cleanup.

Each round goes through the console's API path (arm, countdown, release). After each round the
script checks that stage is IDLE, the failure mode is gone, no release is active, and the
rollout rule serves v1. It finishes with an operator abort to check that path cleans up too.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time

import httpx
from common import RULE_DESCRIPTION, ld_from_env

DEFAULT_ROUNDS = "5xx:3,latency:2,error:3,none:0,5xx:1,latency:3,error:1,latency:1,5xx:2,error:2"
FLAG_KEY = os.environ.get("LD_FLAG_KEY", "checkout-engine")


def initials_for(i: int) -> str:
    return "".join(chr(65 + (i * 7 + k * 3) % 26) for k in range(3)).replace("ASS", "ASA")


class Stage:
    """Talks to stage's admin API. Opens a new connection per call, so a stage restart between
    calls never leaves it holding a dead one."""

    def __init__(self, url: str) -> None:
        self.url = url.rstrip("/")
        self.headers = {"X-Console-Pin": os.environ.get("CONSOLE_PIN", ""), "Connection": "close"}

    def _request(self, method: str, path: str, body: dict | None = None) -> httpx.Response:
        return httpx.request(method, self.url + path, json=body, headers=self.headers, timeout=30.0)

    def state(self) -> dict:
        return self._request("GET", "/admin/state").json()

    def post(self, path: str, body: dict | None = None) -> httpx.Response:
        return self._request("POST", path, body)

    def wait(self, test, timeout: float, seen: list[str] | None = None) -> dict:  # noqa: ANN001
        """Poll until ``test(state)`` is true. A stage that is restarting is waited out."""
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                s = self.state()
            except (httpx.HTTPError, ValueError):
                time.sleep(1.0)
                continue
            phase = s["round"]["phase"]
            if seen is not None and (not seen or seen[-1] != phase):
                seen.append(phase)
            if test(s):
                return s
            time.sleep(0.5)
        raise TimeoutError(f"stage did not reach the expected state in {timeout}s")


def result_or_back_to_idle(seen: list[str]):  # noqa: ANN201
    """True once the round has a result, or fell back to IDLE without one."""

    def test(s: dict) -> bool:
        phase = s["round"]["phase"]
        return phase in ("CAUGHT", "SHIPPED", "TIMEOUT") or (phase == "IDLE" and len(seen) > 1)

    return test


def cleanup_ok(stage: Stage, ld) -> dict:  # noqa: ANN001
    s = stage.state()
    flag = ld.get_flag(FLAG_KEY)
    rule = ld.find_rule(flag, RULE_DESCRIPTION)
    checks = {
        "idle": s["round"]["phase"] == "IDLE",
        "failure_cleared": s["failure_active"] is False,
        "no_active_release": ld.active_release(FLAG_KEY) is None,
        "rule_on_v1": bool(rule) and rule.get("variation") == 0 and not rule.get("rollout"),
    }
    checks["ok"] = all(checks.values())
    return checks


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--stage", default=os.environ.get("STAGE_URL", "http://127.0.0.1:8000"))
    p.add_argument("--rounds", default=os.environ.get("ROUNDS", DEFAULT_ROUNDS))
    p.add_argument("--no-abort-check", action="store_true")
    args = p.parse_args()
    logging.disable(logging.CRITICAL)
    stage, ld = Stage(args.stage), ld_from_env()

    stage.wait(lambda s: s["round"]["phase"] == "IDLE", 120)
    results = []
    started = time.time()
    for i, item in enumerate(args.rounds.split(",")):
        failure, severity = item.split(":")
        expected = "SHIPPED" if failure == "none" else "CAUGHT"
        who = initials_for(i)
        r = stage.post(
            "/admin/round/arm", {"failure": failure, "severity": int(severity), "initials": who}
        )
        row: dict = {"round": i + 1, "initials": who, "failure": failure, "severity": int(severity)}
        if r.status_code != 201:
            row.update({"result": "ARM_FAILED", "detail": r.json(), "pass": False})
            results.append(row)
            print(json.dumps(row), flush=True)
            break
        seen: list[str] = []
        final = stage.wait(result_or_back_to_idle(seen), 420, seen)["round"]
        stage.wait(lambda s: s["round"]["phase"] == "IDLE", 120, seen)
        checks = cleanup_ok(stage, ld)
        row.update(
            {
                "result": final["phase"],
                "seconds": round((final.get("final_ms") or 0) / 1000, 1),
                "regressed": final.get("regressed_metric"),
                "affected": final["counts"].get("affected"),
                "protected": final["counts"].get("protected"),
                "phases": seen,
                "cleanup": checks,
                "pass": final["phase"] == expected and checks["ok"],
            }
        )
        results.append(row)
        print(json.dumps(row), flush=True)

    abort_row = None
    if not args.no_abort_check and all(r["pass"] for r in results):
        stage.post("/admin/round/arm", {"failure": "none", "severity": 0, "initials": "OPS"})
        seen = []
        stage.wait(lambda s: s["round"]["phase"] == "ROLLING", 60, seen)
        time.sleep(6)
        stage.post("/admin/round/abort")
        final = stage.wait(
            lambda s: s["round"]["phase"] in ("TIMEOUT", "CAUGHT", "SHIPPED"), 120, seen
        )
        stage.wait(lambda s: s["round"]["phase"] == "IDLE", 120, seen)
        checks = cleanup_ok(stage, ld)
        abort_row = {
            "abort_check": final["round"]["phase"],
            "message": final["round"]["message"],
            "ld_reason": final["round"]["ld_reason"],
            "phases": seen,
            "cleanup": checks,
            "pass": final["round"]["phase"] == "TIMEOUT" and checks["ok"],
        }
        print(json.dumps(abort_row), flush=True)

    board = stage.state()["leaderboard"]
    summary = {
        "rounds_run": len(results),
        "rounds_passed": sum(1 for r in results if r["pass"]),
        "abort_check_passed": abort_row["pass"] if abort_row else None,
        "minutes": round((time.time() - started) / 60, 1),
        "leaderboard_entries": len(board),
        "leaderboard_top3": [
            [e["initials"], e["failure"], e["severity"], e["time_ms"], e["affected"]]
            for e in board[:3]
        ],
    }
    print("SUMMARY " + json.dumps(summary), flush=True)
    ok = summary["rounds_passed"] == len(args.rounds.split(",")) and (
        abort_row is None or abort_row["pass"]
    )
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
