# Milestone 1: service and traffic

Status on 2026-12-01: **done.** Built, verified through the API, and verified with guarded
rollouts started from the LaunchDarkly UI for each failure mode.

## What is in place

| Piece | State |
|---|---|
| `shop` | Flask under gunicorn and the New Relic agent. One flag evaluation per request. Failure mode from Redis. Rejects any user key that is not `[A-Za-z0-9_-]{1,64}`. Not published on the host. |
| `swarm` | 3,000 stable user keys at 150 requests per second, straight to `shop` inside the Compose network. |
| `redis` | Failure mode key and the `shop:events` channel. |
| `caddy` | Single HTTPS origin. `/api/*` goes to `shop`, everything else returns a placeholder until `stage` exists. HTTP redirects to HTTPS. |
| Compose | `make up` starts all four. `docker compose up -d --scale shop=2` works; Caddy re-resolves `shop` every five seconds. |
| `setup_ld.py` | Creates the flag, the rollout rule, the `request` context kind, and three metrics. A second run makes no API writes. Covered by unit tests. |

`SITE_ADDRESS` sets the hostname Caddy serves. The default `localhost` uses Caddy's internal
certificate authority, so browsers and `curl` need `-k` or the Caddy root certificate trusted. A
public hostname gets a real certificate automatically, which phones will need.

## Verified on 2026-12-01

Through Caddy at `https://localhost`:

- `POST /api/checkout` returns the variation, status, and duration.
- Bad user keys and non-JSON bodies return 400.
- `http://` redirects to `https://` with a 308.

Guarded releases started through the REST API on the full stack, severity 2:

| Failure | Outcome | Seconds to rollback | Metric that regressed |
|---|---|---|---|
| 5xx | reverted | 24.2 | `otel.http.5XX` |
| error | reverted | 28.7 | `otel.http.5XX` |
| latency | reverted | 28.2 | `otel.http.latency` |

The LaunchDarkly flag page showed its own banner after the latency round: "Guarded rollout
audience rolled back automatically after detecting a regression for Average request latency
(OpenTelemetry)".

## The check in the LaunchDarkly UI

The milestone is done when a guarded rollout started in the UI rolls back on each failure mode.
Done on 2026-12-01, driven through a signed-in browser session. Each rollout was started on
the flag's Targeting tab, not through the REST API.

| Failure, severity 3 | Outcome | Seconds to rollback | Metric LaunchDarkly named |
|---|---|---|---|
| latency | rolled back automatically | 22.9 | Average request latency (OpenTelemetry) |
| 5xx | rolled back automatically | 23.3 | User HTTP error rate (OpenTelemetry) |
| error | rolled back automatically | 36.8 | User HTTP error rate (OpenTelemetry) |

All three reverted during the first step, which the UI's default custom schedule sets at 5% of
users. That is half the 10% the API rounds used, and it was still enough. After each one the
flag page showed a banner reading "Guarded rollout audience rolled back automatically after
detecting a regression for" followed by the metric name.

How to repeat it by hand:

1. `make up`, then wait two minutes so the baseline is warm.
2. `make failure FAILURE=latency SEVERITY=3`. Nothing visible changes, since all traffic is on `v1`.
3. In LaunchDarkly, open the `checkout-engine` flag in `production`, Targeting tab.
4. On the "Guarded rollout audience" rule click **Edit**, and change **Serve** from `v1` to
   **Guarded rollout**. Do not use the page's **Release** button. It builds a second rule for
   the same audience.
5. Under **Metrics to monitor**, open the picker, choose **User-defined**, and tick the three
   OpenTelemetry metrics. Close the picker and tick **Automatic rollback** on each row.
6. Leave **Target by** on `user`. The rollout duration does not matter for a failing release.
7. **Review and save**, add a comment, type `production`, and **Save**.
8. The rollback arrives in 20 to 40 seconds and the rule goes back to serving `v1`.
9. `make failure-clear` before the next mode, and `make down` when finished. At this traffic
   level LaunchDarkly receives about 6.4 million spans an hour.

## Notes for later milestones

- The wall should name the metric LaunchDarkly reports. A returned 500 and a raised exception
  both feed `otel.http.5XX` and `otel.http.error`.
- After a release completes, the rule serves `v2` and has to be set back to `v1`.
- gunicorn's keep-alive is 75 seconds. At the default of two seconds the swarm saw a few
  connection read errors per thousand requests.
- `scripts/spike_control_otel.py` is a leftover diagnostic that sends OpenTelemetry-shaped spans.
  Its spans never reached LaunchDarkly and it is not used by the demo. It can be deleted.
