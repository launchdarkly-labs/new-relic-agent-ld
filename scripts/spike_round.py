"""Run one guarded release round and time the rollback.

Sets the failure mode in Redis, starts a guarded release on the rollout rule through the
Environment releases API, polls until LaunchDarkly reports a terminal status, then clears the
failure mode. Writes a JSON record to docs/spike-runs/.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

import redis
from common import RULE_DESCRIPTION, ld_from_env, metric_keys, setup_logging

from shop.failure import FailureMode, clear_failure_mode, set_failure_mode
from stage.ld_api import ROLL_BACK, TERMINAL_STATUSES, LDApiError, percent_steps

FLAG_KEY = os.environ.get("LD_FLAG_KEY", "checkout-engine")
RUNS_DIR = Path(__file__).resolve().parent.parent / "docs" / "spike-runs"


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser()
    p.add_argument("--failure", choices=["none", "latency", "5xx", "error"], default="latency")
    p.add_argument("--severity", type=int, default=2)
    p.add_argument("--steps", default="10:60,25:60,50:60", help="percent:seconds,...")
    p.add_argument("--timeout", type=int, default=int(os.environ.get("ROUND_TIMEOUT_SECONDS", 600)))
    p.add_argument("--poll", type=float, default=5.0)
    p.add_argument("--randomization-unit", default="user")
    p.add_argument("--metrics", default=",".join(metric_keys()))
    p.add_argument("--bypass-health-checks", default="", help="comma list of check kinds")
    p.add_argument("--force-stop", action="store_true", help="stop an active release first")
    p.add_argument("--redis-url", default=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    p.add_argument("--label", default="")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    log = setup_logging()
    ld = ld_from_env()
    r = redis.Redis.from_url(args.redis_url)

    flag = ld.get_flag(FLAG_KEY)
    ids = ld.variation_ids(flag)
    rule = ld.find_rule(flag, RULE_DESCRIPTION)
    if rule is None:
        log.error("rollout rule missing; run scripts/setup_ld.py first")
        return 2

    active = ld.active_release(FLAG_KEY)
    if active:
        if not args.force_stop:
            log.error("a release is already active: %s (%s)", active["id"], active["status"])
            return 3
        ld.stop_release(FLAG_KEY, active["id"], ROLL_BACK, "spike_round: clearing active release")
        time.sleep(2)

    mode = FailureMode(kind=args.failure, severity=args.severity)
    set_failure_mode(r, mode)
    log.info("failure mode set", extra={"extra_fields": {"mode": json.loads(mode.to_json())}})

    body = ld.guarded_release_body(
        original_variation_id=ids["v1"],
        target_variation_id=ids["v2"],
        rule_id=rule["_id"],
        steps=percent_steps(args.steps),
        metric_keys=[m for m in args.metrics.split(",") if m],
        randomization_unit=args.randomization_unit,
        bypass_health_checks=[b for b in args.bypass_health_checks.split(",") if b],
        comment=f"spike_round {args.failure} s{args.severity} {args.label}".strip(),
    )
    record: dict = {
        "label": args.label,
        "failure": args.failure,
        "severity": args.severity,
        "steps": args.steps,
        "randomization_unit": args.randomization_unit,
        "metrics": body["metrics"],
        "swarm_users": os.environ.get("SWARM_USERS"),
        "swarm_rps": os.environ.get("SWARM_RPS"),
        "context_mode": os.environ.get("SHOP_CONTEXT_MODE", "user"),
        "polls": [],
    }
    t0 = time.time()
    try:
        release = ld.start_release(FLAG_KEY, body)
    except LDApiError as exc:
        clear_failure_mode(r)
        record["start_error"] = {"status": exc.status, "body": exc.body}
        log.error("start failed", extra={"extra_fields": record["start_error"]})
        _write(record, args)
        return 4

    release_id = release["id"]
    record["release_id"] = release_id
    record["started_at_ms"] = release.get("startedAt")
    log.info(
        "release started",
        extra={"extra_fields": {"id": release_id, "status": release["status"], "wall_t0": t0}},
    )

    outcome = "timeout"
    while True:
        time.sleep(args.poll)
        rel = ld.get_release(FLAG_KEY, release_id)
        phase = rel["phases"][rel["currentPhaseIndex"] or 0]
        poll = {
            "t": round(time.time() - t0, 1),
            "status": rel["status"],
            "reason": rel.get("statusReason"),
            "step": phase.get("currentStepIndex"),
            "metrics": phase.get("metricStatuses"),
        }
        record["polls"].append(poll)
        log.info("poll", extra={"extra_fields": poll})
        if rel["status"] in TERMINAL_STATUSES:
            outcome = rel["status"]
            break
        if time.time() - t0 > args.timeout:
            ld.stop_release(FLAG_KEY, release_id, ROLL_BACK, "Round ended by operator")
            rel = ld.get_release(FLAG_KEY, release_id)
            break

    clear_failure_mode(r)
    record["outcome"] = outcome
    record["final_status"] = rel["status"]
    record["final_reason"] = rel.get("statusReason")
    record["ended_at_ms"] = rel.get("endedAt")
    if rel.get("startedAt") and rel.get("endedAt"):
        record["time_to_catch_s"] = round((rel["endedAt"] - rel["startedAt"]) / 1000.0, 1)
    record["final_metric_statuses"] = rel["phases"][0].get("metricStatuses")
    log.info(
        "round done",
        extra={
            "extra_fields": {
                k: record.get(k)
                for k in ("outcome", "final_reason", "time_to_catch_s", "final_metric_statuses")
            }
        },
    )
    _write(record, args)
    return 0 if outcome == "reverted" or args.failure == "none" else 1


def _write(record: dict, args: argparse.Namespace) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = f"-{args.label}" if args.label else ""
    name = f"{int(time.time())}-{args.failure}-s{args.severity}{suffix}.json"
    (RUNS_DIR / name).write_text(json.dumps(record, indent=2))


if __name__ == "__main__":
    sys.exit(main())
