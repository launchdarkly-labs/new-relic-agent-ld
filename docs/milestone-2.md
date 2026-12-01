# Milestone 2: wall and rollout control

Status on 2026-12-01: **done.** One command runs a full round and the wall shows it.

## What is in place

| Piece | What it does |
|---|---|
| `stage/app.py` | FastAPI app. Serves the wall, a WebSocket feed, and a PIN-protected admin API. |
| `stage/rounds.py` | The round controller. Starts a guarded release through the LaunchDarkly REST API, follows it, and resets afterward. |
| `stage/hub.py` | Reads `shop:events` from Redis and sends dot changes to wall browsers ten times a second. |
| `stage/registry.py` | Gives each user key a stable dot position and counts users affected and protected. |
| `stage/static/wall.js`, `wall.css`, `templates/wall.html` | The wall. Plain HTML, CSS, and canvas. Sora and Inter are self-hosted. |
| `stage/cli.py` | `make round` runs this inside the stage container. |
| Caddy | Everything except `/api/*` now goes to stage. |

## How a round works

1. `make round FAILURE=latency SEVERITY=2` posts to stage's admin API.
2. stage writes the failure mode to Redis and starts a guarded release on the existing rule.
3. Phase is `ROLLING`. The wall shows dots from the shop event stream and rollout status from
   LaunchDarkly.
4. stage hears flag changes through an SDK listener and also polls the release every three
   seconds as a safety net. It only reads status. It never evaluates the flag for users.
5. LaunchDarkly's verdict decides the phase:
   - `reverted` with `reverted_regression_detected` becomes `CAUGHT`.
   - `completed` becomes `SHIPPED`.
   - any other revert, or the round timeout, becomes `TIMEOUT`.
6. After a hold, phase is `RESETTING`: the failure mode is cleared and the rule is confirmed on
   `v1`, then `IDLE`.

Round state is stored in Redis, so a stage restart picks the round back up.

## Rule 5: never fake the rollback

- `CAUGHT` is entered in one place, only for LaunchDarkly's regression revert. A unit test
  checks that `in_progress` never shows as caught, and another that a manual revert does not.
- The final time is LaunchDarkly's `endedAt` minus `startedAt`, not stage's clock.
- The cyan ripple plays only on a live change from `ROLLING` to `CAUGHT`. An early version drew
  it on page load. That was caught in testing and fixed before any commit.
- Dots change color only when a real request result arrives. After a rollback they turn gray as
  each user's next request comes back on `v1`.

## Verified live on 2026-12-01

| Command | Result on the wall | LaunchDarkly time | Users affected | Users protected |
|---|---|---|---|---|
| `make round FAILURE=5xx SEVERITY=3` | Rolled back by LaunchDarkly, HTTP error rate | 20.0 s | 208 | 2,783 |
| `make round FAILURE=none SEVERITY=0` | Release shipped, all three steps | 122.3 s | 0 | 3,000 |
| `make round FAILURE=latency SEVERITY=2`, with stage restarted six seconds in | Rolled back by LaunchDarkly, Request latency | 26.3 s | 397 | 2,297 |

After the shipped round the rule was back on `v1` with no active release. After each round the
failure mode key was gone from Redis. The first two commands exited 0.

In the restart test the counts cover only requests after the restart, because the user counts
are held in memory. The `make round` process also died with the container it runs in. The round
itself carried on.

Unit tests: 48 passing, covering the registry, the tracker, the controller against a scripted
LaunchDarkly, the PIN checks, and the wall page.

## Things to know

- **Admin API needs the PIN.** `/admin/*` is reachable through Caddy, so every call checks the
  `X-Console-Pin` header against `CONSOLE_PIN`. With no PIN configured the admin API is closed.
- **stage is also on `127.0.0.1:8000`.** Loopback only, for `make round` and local viewing at
  `http://127.0.0.1:8000/wall`.
- **`make round` changed meaning.** It now goes through stage. The Milestone 0 script that talks
  to the REST API directly is `make spike-round`.
- **fastapi is pinned to 0.141.1.** Later releases depend on `opentelemetry-api`, which
  conflicts with the observability plugin's pin in a shared environment, and stage should carry
  no OpenTelemetry at all. The stage image has none.
- **Dots sweep in order.** The swarm cycles users in sequence, so a new rollout appears to wash
  across the grid from the top. Each user makes a request about every 20 seconds.
- **Placeholders.** The New Relic panel, the QR code, and the leaderboard are labeled as
  arriving in Milestones 5, 3, and 4.
- **Logos.** No logo files are in `stage/static/brand/` yet, so the wall shows the product
  names as text. Drop in `launchdarkly.svg` and `newrelic.svg` and they appear.
