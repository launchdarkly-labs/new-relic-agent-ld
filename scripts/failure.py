"""Set, show, or clear the failure mode the new version applies. Lives in Redis, not in a flag.

failure.py set latency 2
failure.py set 5xx 3 --rate 0.5
failure.py show
failure.py clear
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import redis
from common import setup_logging

from shop.failure import (
    FAILURE_KEY,
    KINDS,
    FailureMode,
    clear_failure_mode,
    set_failure_mode,
)


def main() -> int:
    log = setup_logging()
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set")
    s.add_argument("kind", choices=[k for k in KINDS if k != "none"])
    s.add_argument("severity", type=int, choices=[1, 2, 3])
    s.add_argument("--latency-ms", type=int)
    s.add_argument("--rate", type=float)
    sub.add_parser("show")
    sub.add_parser("clear")
    p.add_argument("--redis-url", default=os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    args = p.parse_args()

    client = redis.Redis.from_url(args.redis_url)
    if args.cmd == "set":
        mode = FailureMode(args.kind, args.severity, args.latency_ms, args.rate)
        set_failure_mode(client, mode)
        log.info("failure mode set", extra={"extra_fields": json.loads(mode.to_json())})
    elif args.cmd == "clear":
        clear_failure_mode(client)
        log.info("failure mode cleared")
    mode = FailureMode.from_json(client.get(FAILURE_KEY))
    print(
        json.dumps(
            {
                "kind": mode.kind,
                "severity": mode.severity,
                "effective_latency_ms": mode.effective_latency_ms if mode.kind == "latency" else 0,
                "effective_rate": mode.effective_rate if mode.kind in ("5xx", "error") else 0.0,
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
