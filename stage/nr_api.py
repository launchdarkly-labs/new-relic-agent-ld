"""New Relic NerdGraph client and the wall's New Relic panel.

Shape from https://docs.newrelic.com/docs/apis/nerdgraph/examples/nerdgraph-nrql-tutorial/ :
POST to the GraphQL endpoint with an ``API-Key`` header and
``{ actor { account(id: N) { nrql(query: "...") { results } } } }``.

The panel shows exactly what this query returns. Nothing is computed from the shop event stream.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from typing import Any

import httpx

log = logging.getLogger("stage.nr")

_GQL = (
    "query($id: Int!, $q: Nrql!, $t: Seconds) {"
    " actor { account(id: $id) { nrql(query: $q, timeout: $t) { results } } } }"
)
_SAFE = re.compile(r"^[\w .:-]+$")


class NewRelicError(RuntimeError):
    pass


def _literal(value: str) -> str:
    """Quote a configured name for NRQL. Refuses anything that could break out of the quotes."""
    if not _SAFE.fullmatch(value):
        raise NewRelicError(f"unsafe value for an NRQL string: {value!r}")
    return f"'{value}'"


class NewRelic:
    def __init__(
        self,
        user_key: str,
        account_id: str,
        app_name: str,
        flag_key: str,
        url: str = "https://api.newrelic.com/graphql",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self.account_id = int(account_id) if str(account_id).isdigit() else 0
        self.app_name = app_name
        self.flag_key = flag_key
        self.url = url
        self.configured = bool(user_key and self.account_id)
        self._client = client or httpx.AsyncClient(
            headers={"API-Key": user_key, "Content-Type": "application/json"}, timeout=20.0
        )
        self._entity_guid: str | None = None

    async def aclose(self) -> None:
        await self._client.aclose()

    async def nrql(self, query: str, timeout: int = 15) -> list[dict[str, Any]]:
        resp = await self._client.post(
            self.url,
            json={"query": _GQL, "variables": {"id": self.account_id, "q": query, "t": timeout}},
        )
        log.info(
            "nerdgraph", extra={"extra_fields": {"status": resp.status_code, "nrql": query[:80]}}
        )
        if resp.status_code != 200:
            raise NewRelicError(f"NerdGraph returned HTTP {resp.status_code}")
        data = resp.json()
        if data.get("errors"):
            raise NewRelicError(str(data["errors"])[:300])
        return data["data"]["actor"]["account"]["nrql"]["results"]

    def panel_query(
        self,
        window_seconds: int = 30,
        *,
        since_ms: int | None = None,
        until_ms: int | None = None,
    ) -> str:
        """P95 duration and error rate by flag variation, for one window."""
        if since_ms is not None and until_ms is not None:
            window = f"SINCE {int(since_ms)} UNTIL {int(until_ms)}"
        else:
            window = f"SINCE {int(window_seconds)} seconds ago"
        # Transaction events, not Span events: they are queryable within seconds, where spans
        # take minutes. ``checkout.variation`` is set by shop from its one flag evaluation.
        return (
            "SELECT percentile(duration, 95) * 1000 AS p95_ms, "
            "percentage(count(*), WHERE http.statusCode >= 500) AS error_pct, "
            "count(*) AS requests "
            f"FROM Transaction WHERE appName = {_literal(self.app_name)} "
            "AND checkout.variation IS NOT NULL "
            f"FACET checkout.variation {window}"
        )

    @staticmethod
    def parse_panel(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
        rows = []
        for r in results:
            p95 = r.get("p95_ms")
            if isinstance(p95, dict):  # percentile can come back as {"95": value}
                p95 = next(iter(p95.values()), None)
            rows.append(
                {
                    "variation": str(r.get("facet") or r.get("checkout.variation")),
                    "p95_ms": None if p95 is None else round(float(p95), 1),
                    "error_pct": round(float(r.get("error_pct") or 0.0), 2),
                    "requests": int(r.get("requests") or 0),
                }
            )
        rows.sort(key=lambda row: row["variation"])
        return rows

    async def panel(self, window_seconds: int = 30, **window: Any) -> list[dict[str, Any]]:
        return self.parse_panel(await self.nrql(self.panel_query(window_seconds, **window)))

    async def entity_guid(self) -> str | None:
        """The APM entity GUID, for links into New Relic. Asked once and remembered."""
        if self._entity_guid:
            return self._entity_guid
        rows = await self.nrql(
            f"SELECT latest(entity.guid) AS guid FROM Transaction "
            f"WHERE appName = {_literal(self.app_name)} SINCE 1 day ago"
        )
        guid = rows[0].get("guid") if rows else None
        self._entity_guid = guid if isinstance(guid, str) else None
        return self._entity_guid


class NewRelicPanel:
    """Polls New Relic on a fixed interval and keeps the latest answer for the wall."""

    def __init__(self, nr: NewRelic, window_seconds: int = 30, interval: float = 5.0) -> None:
        self.nr = nr
        self.window_seconds = window_seconds
        self.interval = interval
        self.latest: dict[str, Any] = {
            "connected": False,
            "rows": [],
            "window_s": window_seconds,
            "fetched_at": None,
            "error": "" if nr.configured else "New Relic keys are not configured",
        }

    def public(self) -> dict[str, Any]:
        out = dict(self.latest)
        fetched = out.pop("fetched_at")
        out["age_s"] = None if fetched is None else round(time.time() - fetched, 1)
        return out

    async def poll_once(self) -> None:
        try:
            rows = await self.nr.panel(self.window_seconds)
            self.latest = {
                "connected": True,
                "rows": rows,
                "window_s": self.window_seconds,
                "fetched_at": time.time(),
                "error": "",
            }
        except (NewRelicError, httpx.HTTPError, KeyError, ValueError) as exc:
            log.warning("new relic panel query failed: %s", exc)
            self.latest = {**self.latest, "connected": False, "error": "New Relic did not answer"}

    async def run(self) -> None:
        if not self.nr.configured:
            return
        while True:
            await self.poll_once()
            await asyncio.sleep(self.interval)
