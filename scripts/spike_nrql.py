"""NerdGraph NRQL queries for spike questions 7 and 8.

Shape from https://docs.newrelic.com/docs/apis/nerdgraph/examples/nerdgraph-nrql-tutorial/ :
POST https://api.newrelic.com/graphql with header ``API-Key`` and
``{ actor { account(id: N) { nrql(query: "...") { results } } } }``.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

import httpx
from common import require_env, setup_logging

NERDGRAPH_URL = os.environ.get("NEW_RELIC_GRAPHQL_URL", "https://api.newrelic.com/graphql")


def nrql(user_key: str, account_id: str, query: str, timeout: int = 60) -> list[dict]:
    gql = (
        "query($id: Int!, $q: Nrql!, $t: Seconds) {"
        " actor { account(id: $id) { nrql(query: $q, timeout: $t) { results } } } }"
    )
    resp = httpx.post(
        NERDGRAPH_URL,
        headers={"API-Key": user_key, "Content-Type": "application/json"},
        json={"query": gql, "variables": {"id": int(account_id), "q": query, "t": timeout}},
        timeout=timeout + 10,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("errors"):
        raise RuntimeError(json.dumps(data["errors"]))
    return data["data"]["actor"]["account"]["nrql"]["results"]


def presets(app: str, flag: str, since: str) -> dict[str, str]:
    where = f"appName = '{app}'"
    return {
        "span_keyset": (
            f"SELECT keyset() FROM Span WHERE {where} AND feature_flag.key IS NOT NULL "
            f"SINCE {since}"
        ),
        "by_variation": (
            "SELECT count(*), average(duration) * 1000 AS avg_ms, "
            "percentile(duration, 95) * 1000 AS p95_ms, "
            "filter(count(*), WHERE http.statusCode >= 500) AS http_5xx, "
            "filter(count(*), WHERE error.class IS NOT NULL) AS errors "
            f"FROM Span WHERE {where} AND feature_flag.key = '{flag}' "
            f"FACET feature_flag.result.value SINCE {since}"
        ),
        "context_ids": (
            "SELECT uniqueCount(feature_flag.context.id), latest(feature_flag.context.id) "
            f"FROM Span "
            f"WHERE {where} AND feature_flag.key = '{flag}' SINCE {since}"
        ),
        "status_codes": (
            f"SELECT count(*) FROM Span WHERE {where} "
            f"FACET http.statusCode, response.status SINCE {since}"
        ),
        "ingest_gb": (
            "SELECT bytecountestimate() / 1e9 AS gb FROM Span, Transaction, TransactionError, "
            f"TransactionTrace, Metric WHERE {where} SINCE {since}"
        ),
        "span_count": f"SELECT count(*) FROM Span WHERE {where} SINCE {since}",
        "txn_count": f"SELECT count(*) FROM Transaction WHERE {where} SINCE {since}",
    }


def main() -> int:
    setup_logging()
    env = require_env("NEW_RELIC_USER_KEY", "NEW_RELIC_ACCOUNT_ID")
    p = argparse.ArgumentParser()
    p.add_argument("--app", default=os.environ.get("NEW_RELIC_APP_NAME", "break-the-release-shop"))
    p.add_argument("--flag", default=os.environ.get("LD_FLAG_KEY", "checkout-engine"))
    p.add_argument("--since", default="1 hour ago")
    p.add_argument("--only", default="", help="comma list of preset names")
    p.add_argument("--nrql", default="", help="run one arbitrary NRQL query instead")
    args = p.parse_args()

    if args.nrql:
        print(
            json.dumps(
                nrql(env["NEW_RELIC_USER_KEY"], env["NEW_RELIC_ACCOUNT_ID"], args.nrql), indent=2
            )
        )
        return 0
    wanted = set(args.only.split(",")) if args.only else None
    out: dict[str, object] = {}
    for name, q in presets(args.app, args.flag, args.since).items():
        if wanted and name not in wanted:
            continue
        try:
            out[name] = {
                "nrql": q,
                "results": nrql(env["NEW_RELIC_USER_KEY"], env["NEW_RELIC_ACCOUNT_ID"], q),
            }
        except (httpx.HTTPError, RuntimeError) as exc:
            out[name] = {"nrql": q, "error": str(exc)}
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
