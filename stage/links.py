"""Deep links for the operator: the flag's Monitoring tab and the round's traces."""

from __future__ import annotations

import base64
import json
from urllib.parse import quote


def ld_monitoring_url(app_base: str, project: str, flag: str, env: str) -> str:
    """The flag's Monitoring tab. Path confirmed against the LaunchDarkly UI on 2026-12-01."""
    return (
        f"{app_base.rstrip('/')}/projects/{quote(project)}/flags/{quote(flag)}/monitoring"
        f"?env={quote(env)}&selected-env={quote(env)}"
    )


def nr_traces_url(account_id: int, entity_guid: str, begin_ms: int, end_ms: int) -> str:
    """The service's distributed traces in New Relic for a time window."""
    return (
        "https://one.newrelic.com/nr1-core/distributed-tracing/distributed-trace-list/"
        f"{quote(entity_guid)}?account={int(account_id)}&begin={int(begin_ms)}&end={int(end_ms)}"
    )


def nr_query_url(account_id: int, nrql: str) -> str:
    """Open an NRQL query in New Relic's query builder."""
    pane = {
        "nerdletId": "data-exploration.query-builder",
        "initialActiveInterface": "nrqlEditor",
        "initialAccountId": int(account_id),
        "initialNrqlValue": nrql,
        "initialChartType": "table",
    }
    encoded = base64.b64encode(json.dumps(pane).encode()).decode()
    return (
        "https://one.newrelic.com/launcher/data-exploration.query-builder"
        f"?platform[accountId]={int(account_id)}&pane={quote(encoded)}"
    )
