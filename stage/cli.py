"""Run one full round from the command line and follow it to the end.

python -m stage.cli round --failure latency --severity 2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import httpx


def main() -> int:
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("round")
    r.add_argument("--failure", default="latency", choices=["none", "latency", "5xx", "error"])
    r.add_argument("--severity", type=int, default=2)
    r.add_argument("--initials", default="", help="three letters to put the round on the board")
    sub.add_parser("state")
    sub.add_parser("abort")
    sub.add_parser("clear-leaderboard")
    sub.add_parser("replay")
    sub.add_parser("replay-stop")
    p.add_argument("--url", default=os.environ.get("STAGE_URL", "http://127.0.0.1:8000"))
    args = p.parse_args()

    pin = os.environ.get("CONSOLE_PIN", "")
    client = httpx.Client(base_url=args.url, headers={"X-Console-Pin": pin}, timeout=30.0)

    if args.cmd == "state":
        print(json.dumps(client.get("/admin/state").json(), indent=2))
        return 0
    if args.cmd == "replay":
        resp = client.post("/admin/replay/start", json={})
        print(json.dumps(resp.json()))
        return 0 if resp.status_code == 201 else 1
    if args.cmd == "replay-stop":
        print(json.dumps(client.post("/admin/replay/stop").json()))
        return 0
    if args.cmd == "clear-leaderboard":
        print(json.dumps(client.post("/admin/leaderboard/clear").json()))
        return 0
    if args.cmd == "abort":
        print(json.dumps(client.post("/admin/round/abort").json()["round"], indent=2))
        return 0

    resp = client.post(
        "/admin/round/start",
        json={"failure": args.failure, "severity": args.severity, "initials": args.initials},
    )
    if resp.status_code != 201:
        print(json.dumps({"start_failed": resp.status_code, "body": resp.json()}))
        return 2
    last = None
    result = None
    deadline = time.time() + float(os.environ.get("ROUND_TIMEOUT_SECONDS", "600")) + 120
    while time.time() < deadline:
        state = client.get("/admin/state").json()["round"]
        line = (
            state["phase"],
            state["ld_status"],
            state["ld_reason"],
            state["step_index"],
            state["allocation_pct"],
            state["regressed_metric"],
        )
        if line != last:
            print(
                json.dumps(
                    {
                        "phase": state["phase"],
                        "ld_status": state["ld_status"],
                        "ld_reason": state["ld_reason"],
                        "step": state["step_index"],
                        "percent": state["allocation_pct"],
                        "regressed": state["regressed_metric"],
                        "elapsed_s": round(state["elapsed_ms"] / 1000, 1),
                        "counts": state["counts"],
                    }
                ),
                flush=True,
            )
            last = line
        if state["phase"] in ("CAUGHT", "SHIPPED", "TIMEOUT"):
            result = state
        if state["phase"] == "IDLE" and result is not None:
            break
        time.sleep(1.0)
    if result is None:
        print(json.dumps({"error": "round did not finish"}))
        return 3
    print(
        json.dumps(
            {
                "result": result["phase"],
                "message": result["message"],
                "seconds": round((result["final_ms"] or 0) / 1000, 1),
                "regressed_metric": result["regressed_metric"],
                "users_affected": result["counts"].get("affected"),
                "users_protected": result["counts"].get("protected"),
            }
        )
    )
    expected = "SHIPPED" if args.failure == "none" else "CAUGHT"
    return 0 if result["phase"] == expected else 1


if __name__ == "__main__":
    sys.exit(main())
