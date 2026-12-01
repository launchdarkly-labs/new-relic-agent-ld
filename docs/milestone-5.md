# Milestone 5: New Relic panel and links

Status on 2026-12-01: **done.** The wall's New Relic panel shows the same numbers as New Relic's
own UI for the same window, and the three operator links open the right pages.

## What is in place

| Piece | What it does |
|---|---|
| `stage/nr_api.py` | NerdGraph client and a poller that asks New Relic every five seconds. |
| Wall, right panel | P95 latency and error rate for the current version and the new version, over the last 30 seconds, with the sample size and how old the answer is. |
| `shop` | Records the evaluated variation on the New Relic transaction as `checkout.variation`. |
| `stage/links.py`, `/admin/links` | Links to the flag's Monitoring tab in LaunchDarkly, the round's traces in New Relic, and the panel's query in New Relic. |
| Console | A "Look closer" row with those three links. |
| `/admin/newrelic` | Runs the panel's query for a fixed window, for comparing against New Relic's UI. |

## The query

```
SELECT percentile(duration, 95) * 1000 AS p95_ms,
       percentage(count(*), WHERE http.statusCode >= 500) AS error_pct,
       count(*) AS requests
FROM Transaction
WHERE appName = 'break-the-release-shop' AND checkout.variation IS NOT NULL
FACET checkout.variation SINCE 30 seconds ago
```

The panel shows exactly what this returns. Nothing in it is computed from the shop event
stream. When New Relic does not answer, the panel says so and shows no numbers.

## Why Transaction events and not Span events

This is the answer to spike question 7 revised by measurement.

The agent's hook writes `feature_flag.result.value` on a span, so the first version of the
panel queried `Span`. Measured on the live stack:

| Event type | Age of the newest queryable event |
|---|---|
| Span | about 160 seconds |
| Transaction | 7 to 10 seconds |

Spans are harvested once a minute and then take over a minute more to become queryable. A
rollback takes about 25 seconds, so a span-based panel would show the damage two minutes after
the round ended. Transaction events are harvested every five seconds.

Transaction events already carry `http.statusCode` and `duration` but not the flag variation.
So `shop` now makes one extra call after its single flag evaluation:

```python
newrelic.agent.add_custom_attribute("checkout.variation", variation)
```

That is the value the evaluation returned, recorded through the New Relic agent's own API. It
is not a second evaluation, not a `track()` call, and not OpenTelemetry. The guarded rollout's
metrics still come only from the spans the agent forwards to LaunchDarkly. The panel is a
second, independent view of the same requests.

It also solves the earlier problem that the flag variation and the HTTP status sat on
different spans.

## Verified live on 2026-12-01

**The panel leads the rollback.** In a slow query round at level 3, New Relic showed the new
version's P95 at 1,539 ms when the round timer read 8.4 seconds. LaunchDarkly rolled back at
27.3 seconds. In a bad deploy round at level 3, the panel showed a 67% error rate on the new
version at 13 seconds, against 0.0% on the current version. The round injects a 70% failure rate.

**The numbers match New Relic's UI.** After the bad deploy round, the panel's query was run for
a fixed 86-second window covering the round, through `/admin/newrelic`, and the same query was
opened in New Relic's query builder with the console's link.

| | stage | New Relic UI |
|---|---|---|
| Current version, P95 | 42.5 ms | 42.48 |
| Current version, error rate | 0.0% | 0% |
| Current version, requests | 1,679 | 1.68 k |
| New version, P95 | 39.8 ms | 39.795 |
| New version, error rate | 68.83% | 68.83% |
| New version, requests | 77 | 77 |

**The links.**

- LaunchDarkly: opens the `checkout-engine` flag's Monitoring tab in `production`.
- New Relic traces: opened the service's trace list for 21:16 to 21:18 UTC, the round's window
  with some margin, showing 884 traces.
- New Relic query: opened the query builder with the panel's query and results.

Unit tests: 88 passing. The 12 new ones mock NerdGraph and cover the request shape, row parsing,
failures, quoting of configured names, the links, and the PIN on the new endpoints.

## Things to know

- **The numbers are a sample.** New Relic keeps at most 1,200 transaction events a minute from
  one agent, out of about 9,000 requests. The panel says "sampled requests" for that reason.
  At a 10% rollout the new version has only 15 to 60 samples in the window, so its P95 moves
  around early in a round.
- **The window is 30 seconds** and the data is about 10 seconds old, so the panel reflects
  roughly the period from 40 to 10 seconds ago. `NR_PANEL_WINDOW_SECONDS` and
  `NR_PANEL_INTERVAL_SECONDS` change it.
- **The traces link is a time window, not a filter.** It shows all of the service's traces
  around the round. Individual traces still take a few minutes to appear, because traces are
  built from spans.
- **Operators need to be signed in** to LaunchDarkly and New Relic in the console's browser for
  the links to open.
- **Colors.** P95 turns orange at 300 ms or more, and error rate turns pink at 1% or more.
