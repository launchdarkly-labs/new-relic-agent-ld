# Milestone 1: service and traffic

Status on 2026-12-01: built and verified through the API. The manual check in the LaunchDarkly
UI is still to be done by a person.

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

## Still to do: the manual check in the LaunchDarkly UI

The milestone is done when a guarded rollout started by hand in the UI rolls back on each
failure mode. The API runs above exercise the same LaunchDarkly backend, but nobody has clicked
through the UI yet. The UI's release builder was opened once and closed without saving.

For each of `latency`, `5xx`, and `error`:

1. `make up`, then wait two minutes so the baseline is warm.
2. `make failure FAILURE=latency SEVERITY=2`. Nothing visible changes yet, since all traffic is on `v1`.
3. In LaunchDarkly, open the `checkout-engine` flag in `production` and click **Release**.
4. Roll out from `v1` to `v2` by `user`.
5. Under **Monitor for regressions**, pick the three OpenTelemetry metrics and turn on auto
   rollback for each.
6. The builder warns that a rule already targets this audience. Either release on the existing
   "Guarded rollout audience" rule from its menu, or delete that rule first and let the builder
   create one. If you delete it, run `make setup` afterward to put it back.
7. Change the steps from the default four hours to one minute each, for example 10%, 25%, 50%.
8. Review and save. The rollback should arrive within about a minute.
9. `make failure-clear`, and confirm the rule serves `v1` again before the next mode.
10. `make down` when finished. At this traffic level LaunchDarkly receives about 6.4 million
    spans an hour.

## Notes for later milestones

- The wall should name the metric LaunchDarkly reports. A returned 500 and a raised exception
  both feed `otel.http.5XX` and `otel.http.error`.
- After a release completes, the rule serves `v2` and has to be set back to `v1`.
- gunicorn's keep-alive is 75 seconds. At the default of two seconds the swarm saw a few
  connection read errors per thousand requests.
- `scripts/spike_control_otel.py` is a leftover diagnostic that sends OpenTelemetry-shaped spans.
  Its spans never reached LaunchDarkly and it is not used by the demo. It can be deleted.
