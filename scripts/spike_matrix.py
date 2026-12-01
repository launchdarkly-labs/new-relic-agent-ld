"""Run spike_round.py for every failure mode and severity, resetting the rule between rounds."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

from common import RULE_DESCRIPTION, ld_from_env, setup_logging

from stage.ld_api import ROLL_BACK, LDApi

FLAG_KEY = os.environ.get("LD_FLAG_KEY", "checkout-engine")
HERE = Path(__file__).resolve().parent
DEFAULT_MATRIX = "5xx:3,5xx:2,5xx:1,error:3,error:2,error:1,latency:3,latency:2,latency:1,none:0"


def reset_rule(ld: LDApi) -> str:
    """Stop any active release and make the rollout rule serve v1 again."""
    active = ld.active_release(FLAG_KEY)
    if active:
        ld.stop_release(FLAG_KEY, active["id"], ROLL_BACK, "spike_matrix: reset")
        time.sleep(2)
    flag = ld.get_flag(FLAG_KEY)
    ids = ld.variation_ids(flag)
    rule = ld.find_rule(flag, RULE_DESCRIPTION)
    if rule is None:
        return "rule missing"
    if rule.get("variation") == 0 and not rule.get("rollout"):
        return "already v1"
    ld.patch_flag(
        FLAG_KEY,
        [{"kind": "updateRuleVariationOrRollout", "ruleId": rule["_id"], "variationId": ids["v1"]}],
        comment="spike_matrix: rule back to v1",
    )
    return "reset to v1"


def main() -> int:
    log = setup_logging()
    ld = ld_from_env()
    matrix = os.environ.get("SPIKE_MATRIX", DEFAULT_MATRIX).split(",")
    steps = os.environ.get("SPIKE_STEPS", "10:60,25:60,50:60")
    timeout = os.environ.get("SPIKE_TIMEOUT", "240")
    gap = float(os.environ.get("SPIKE_GAP_SECONDS", "30"))
    label = os.environ.get("SPIKE_LABEL", "matrix")
    summary: list[dict] = []
    for item in matrix:
        failure, severity = item.split(":")
        log.info("reset", extra={"extra_fields": {"result": reset_rule(ld)}})
        time.sleep(gap)
        before = set((HERE.parent / "docs" / "spike-runs").glob("*.json"))
        proc = subprocess.run(
            [
                sys.executable,
                str(HERE / "spike_round.py"),
                "--failure",
                failure,
                "--severity",
                severity,
                "--steps",
                steps,
                "--timeout",
                timeout,
                "--label",
                label,
            ],
            capture_output=True,
            text=True,
        )
        new = sorted(set((HERE.parent / "docs" / "spike-runs").glob("*.json")) - before)
        rec = json.loads(new[-1].read_text()) if new else {}
        row = {
            "failure": failure,
            "severity": int(severity),
            "exit": proc.returncode,
            "outcome": rec.get("outcome"),
            "reason": rec.get("final_reason"),
            "time_to_catch_s": rec.get("time_to_catch_s"),
            "metrics": rec.get("final_metric_statuses"),
            "start_error": rec.get("start_error"),
        }
        summary.append(row)
        print(json.dumps(row), flush=True)
    log.info("final reset", extra={"extra_fields": {"result": reset_rule(ld)}})
    print("SUMMARY " + json.dumps(summary), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
