"""Print what LaunchDarkly has: metrics in the project, trace usage, context kinds last seen."""

from __future__ import annotations

import json
import logging
import sys

from common import ld_from_env, setup_logging


def main() -> int:
    setup_logging()
    logging.getLogger("stage.ld_api").setLevel(logging.WARNING)
    ld = ld_from_env()
    metrics = [
        {
            "key": m["key"],
            "kind": m.get("kind"),
            "eventKey": m.get("eventKey"),
            "isNumeric": m.get("isNumeric"),
            "analysisUnits": m.get("analysisUnits"),
            "lastSeen": m.get("lastSeen"),
        }
        for m in ld.list_metrics()
    ]
    usage = ld._request(
        "GET",
        "/api/v2/usage/observability/traces",
        params={"projectKey": ld.project, "aggregationType": "incremental"},
        beta=True,
    )
    kinds = {k["key"]: k.get("lastSeen") for k in ld.list_context_kinds()}
    out = {
        "metrics": metrics,
        "trace_usage": {"metadata": usage.get("metadata"), "series": usage.get("series")},
        "context_kinds_last_seen": kinds,
    }
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
