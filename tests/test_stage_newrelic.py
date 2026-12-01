"""Milestone 5: the New Relic panel and operator links. NerdGraph is mocked."""

import base64
import json
from urllib.parse import parse_qs, unquote, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient

from stage.app import create_app
from stage.config import Settings
from stage.links import ld_monitoring_url, nr_query_url, nr_traces_url
from stage.nr_api import NewRelic, NewRelicError, NewRelicPanel
from stage.store import MemoryStore
from tests.test_stage_rounds import FakeLD, release

RESULTS = [
    {"facet": "v2", "p95_ms": 1543.21, "error_pct": 0, "requests": 84},
    {"facet": "v1", "p95_ms": {"95": 36.62}, "error_pct": 0.5, "requests": 812},
]


def make_nr(handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return NewRelic(
        "NRAK-test", "1234567", "break-the-release-shop", "checkout-engine", client=client
    )


def answering(results, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"data": {"actor": {"account": {"nrql": {"results": results}}}}}
        )

    return handler


def test_panel_query_facets_by_variation_on_the_flag_span():
    nr = make_nr(answering([]))
    q = nr.panel_query(60)
    assert "percentile(duration, 95) * 1000 AS p95_ms" in q
    assert "percentage(count(*), WHERE http.statusCode >= 500) AS error_pct" in q
    assert "FROM Transaction WHERE appName = 'break-the-release-shop'" in q
    assert "checkout.variation IS NOT NULL" in q
    assert q.endswith("FACET checkout.variation SINCE 60 seconds ago")
    fixed = nr.panel_query(since_ms=1000, until_ms=2000)
    assert fixed.endswith("SINCE 1000 UNTIL 2000")


def test_configured_names_cannot_break_out_of_the_nrql_string():
    nr = make_nr(answering([]))
    nr.app_name = "x' OR 1=1 --"
    with pytest.raises(NewRelicError):
        nr.panel_query()


@pytest.mark.asyncio
async def test_panel_sends_the_documented_request_and_parses_rows():
    seen = []
    nr = make_nr(answering(RESULTS, seen))
    rows = await nr.panel(60)
    assert rows == [
        {"variation": "v1", "p95_ms": 36.6, "error_pct": 0.5, "requests": 812},
        {"variation": "v2", "p95_ms": 1543.2, "error_pct": 0.0, "requests": 84},
    ]
    body = seen[0]
    assert "actor { account(id: $id) { nrql(query: $q" in body["query"]
    assert body["variables"]["id"] == 1234567
    assert body["variables"]["q"] == nr.panel_query(60)


@pytest.mark.asyncio
async def test_nerdgraph_errors_are_raised():
    def errors(request):
        return httpx.Response(200, json={"errors": [{"message": "bad nrql"}]})

    with pytest.raises(NewRelicError):
        await make_nr(errors).nrql("SELECT 1")
    with pytest.raises(NewRelicError):
        await make_nr(lambda r: httpx.Response(403, json={})).nrql("SELECT 1")


@pytest.mark.asyncio
async def test_poller_keeps_latest_rows_and_reports_a_failure_without_inventing_numbers():
    nr = make_nr(answering(RESULTS))
    panel = NewRelicPanel(nr, window_seconds=60)
    assert panel.public()["connected"] is False and panel.public()["rows"] == []
    await panel.poll_once()
    public = panel.public()
    assert public["connected"] is True and public["window_s"] == 60
    assert [r["variation"] for r in public["rows"]] == ["v1", "v2"]
    assert public["age_s"] is not None and public["age_s"] < 5

    nr._client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    await panel.poll_once()
    assert panel.public()["connected"] is False
    assert panel.public()["error"] == "New Relic did not answer"


def test_unconfigured_new_relic_says_so():
    nr = NewRelic("", "", "app", "flag", client=httpx.AsyncClient())
    assert nr.configured is False
    assert NewRelicPanel(nr).public()["error"] == "New Relic keys are not configured"


def test_launchdarkly_monitoring_link():
    url = ld_monitoring_url(
        "https://app.launchdarkly.com", "break-the-release", "checkout-engine", "production"
    )
    assert url == (
        "https://app.launchdarkly.com/projects/break-the-release/flags/checkout-engine/monitoring"
        "?env=production&selected-env=production"
    )


def test_new_relic_links():
    traces = nr_traces_url(1234567, "GUID123", 1000, 2000)
    assert traces == (
        "https://one.newrelic.com/nr1-core/distributed-tracing/distributed-trace-list/GUID123"
        "?account=1234567&begin=1000&end=2000"
    )
    query = nr_query_url(1234567, "SELECT count(*) FROM Span")
    pane = json.loads(base64.b64decode(unquote(parse_qs(urlparse(query).query)["pane"][0])))
    assert pane["initialNrqlValue"] == "SELECT count(*) FROM Span"
    assert pane["initialAccountId"] == 1234567


@pytest.fixture
def client():
    settings = Settings(
        console_pin="4321",
        ld_project_key="break-the-release",
        ld_env_key="production",
        ld_flag_key="checkout-engine",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        q = json.loads(request.content)["variables"]["q"]
        results = [{"guid": "GUID123"}] if "entity.guid" in q else RESULTS
        return httpx.Response(
            200, json={"data": {"actor": {"account": {"nrql": {"results": results}}}}}
        )

    app = create_app(
        settings,
        ld=FakeLD([release("in_progress", started=1000)]),
        store=MemoryStore(),
        nr=make_nr(handler),
        background=False,
    )
    with TestClient(app) as c:
        yield c


def test_links_endpoint_needs_the_pin_and_builds_all_three(client):
    assert client.get("/admin/links").status_code == 401
    links = client.get("/admin/links", headers={"X-Console-Pin": "4321"}).json()
    assert links["launchdarkly_monitoring"].endswith(
        "/projects/break-the-release/flags/checkout-engine/monitoring?env=production&selected-env=production"
    )
    assert "/distributed-trace-list/GUID123?account=1234567&begin=" in links["newrelic_traces"]
    assert links["newrelic_query"].startswith("https://one.newrelic.com/launcher/")
    assert links["window"]["end_ms"] > links["window"]["begin_ms"]


def test_fixed_window_endpoint_returns_rows_and_the_exact_query(client):
    assert client.get("/admin/newrelic?since_ms=1000&until_ms=2000").status_code == 401
    r = client.get("/admin/newrelic?since_ms=1000&until_ms=2000", headers={"X-Console-Pin": "4321"})
    body = r.json()
    assert r.status_code == 200
    assert body["nrql"].endswith("SINCE 1000 UNTIL 2000")
    assert [row["variation"] for row in body["rows"]] == ["v1", "v2"]


def test_wall_messages_carry_the_new_relic_panel(client):
    with client.websocket_connect("/ws/wall") as ws:
        hello = ws.receive_json()
        assert hello["nr"]["connected"] is False and hello["nr"]["rows"] == []
    assert "Not connected yet" not in client.get("/wall").text
