"""Find the shortest step duration the Environment releases API accepts.

Starts a guarded release with a single short step and stops it right away. Reports the first
duration accepted and the error text for rejected ones.
"""

from __future__ import annotations

import json
import os
import sys
import time

from common import RULE_DESCRIPTION, ld_from_env, metric_keys, setup_logging

from stage.ld_api import ROLL_BACK, LDApiError

FLAG_KEY = os.environ.get("LD_FLAG_KEY", "checkout-engine")
CANDIDATES_MS = [1_000, 10_000, 30_000, 60_000, 120_000, 300_000]


def main() -> int:
    log = setup_logging()
    ld = ld_from_env()
    flag = ld.get_flag(FLAG_KEY)
    ids = ld.variation_ids(flag)
    rule = ld.find_rule(flag, RULE_DESCRIPTION)
    if rule is None:
        log.error("rollout rule missing; run scripts/setup_ld.py first")
        return 2
    if ld.active_release(FLAG_KEY):
        log.error("a release is active; stop it first")
        return 3
    bypass = [b for b in os.environ.get("BYPASS_HEALTH_CHECKS", "").split(",") if b]
    results: list[dict] = []
    for ms in CANDIDATES_MS:
        body = ld.guarded_release_body(
            original_variation_id=ids["v1"],
            target_variation_id=ids["v2"],
            rule_id=rule["_id"],
            steps=[{"allocation": 10000, "durationMillis": ms}],
            metric_keys=metric_keys(),
            bypass_health_checks=bypass or None,
            comment=f"spike_schedule probe {ms} ms",
        )
        try:
            rel = ld.start_release(FLAG_KEY, body)
            results.append({"durationMillis": ms, "accepted": True})
            ld.stop_release(FLAG_KEY, rel["id"], ROLL_BACK, "spike_schedule probe stop")
            time.sleep(2)
            break
        except LDApiError as exc:
            results.append(
                {"durationMillis": ms, "accepted": False, "status": exc.status, "body": exc.body}
            )
            if (
                exc.status == 400
                and isinstance(exc.body, dict)
                and exc.body.get("code") == "health_checks_failed"
            ):
                log.error("health checks failed; set BYPASS_HEALTH_CHECKS or send traffic first")
                break
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
