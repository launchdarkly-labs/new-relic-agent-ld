# Break the Release: build spec

A conference demo showing New Relic and LaunchDarkly working together. An attendee ships a bad release. A wall of dots shows who gets hurt. LaunchDarkly catches the regression using telemetry from the New Relic Python agent and rolls the release back. Attendees join the rollout from their phones with a QR code.

Read `CLAUDE.md` first. It holds the rules that must not be broken.

## 1. The claim this demo makes

"The signal that triggered this rollback came from the New Relic Python agent."

Everything in the build protects that claim. The guarded rollout's metrics must be fed by spans the New Relic agent forwards to LaunchDarkly. No `track()` calls, no OpenTelemetry sidecar, no simulated rollback.

## 2. What the audience sees

**The wall (big screen).** Three zones on one page:

- Center: a grid of dots, one per active user. Gray is the current version. Lime is the new version and healthy. Orange is slow. Pink is an error. Phone users get a white ring and their nickname.
- Left panel, labeled "LaunchDarkly": rollout stage, percent on the new version, rollout status, which metric regressed.
- Right panel, labeled "New Relic": P95 latency and error rate by flag variation, queried from New Relic.
- Footer: QR code, join URL, leaderboard.
- Big counters: round timer, users affected, users protected.

**The phone (attendee).** Scan the QR code, get a nickname such as "Brave Otter", and become a user in the rollout. The phone places a fake order every two seconds and shows the result: fast, slow, or failed. It names the version the phone is on. When the rollback fires it says so.

**The console (tablet at the booth, PIN-protected).** One attendee at a time picks what to ship:

| Choice | What the new version does | Metric expected to catch it |
|---|---|---|
| Slow query | Adds latency to each request | `otel.http.latency` |
| Bad deploy | Returns HTTP 500 without raising | `otel.http.5XX` |
| Unhandled exception | Raises inside the request handler | `otel.http.error` |
| Good release | Nothing wrong | None. Rollout completes. |

Each bad choice has three severity levels. Calibrate them in Milestone 0 so every level is caught reliably.

**The round.**

1. `IDLE`: attract mode. Calm gray wall, QR code, "Scan to join. Then break the release."
2. `ARMED`: attendee picks a failure and enters three arcade initials. Countdown.
3. `ROLLING`: the guarded rollout starts. Lime spreads. Bad dots appear. Timer runs.
4. `CAUGHT`: LaunchDarkly rolls back. Dots fade to gray. Score shows: time to catch, users affected, users protected.
5. `RESETTING`: failure mode off, flag confirmed back on the current version, short cooldown.
6. Back to `IDLE`.

Other end states: `SHIPPED` (good release reached 100%) and `TIMEOUT` (no rollback within the limit: stop the rollout through the API and show "Round ended by operator").

## 3. Architecture

All Python. Front end is plain HTML, CSS, and JavaScript with no build step.

| Component | What it is | Notes |
|---|---|---|
| `shop` | Flask app. The service under release. | New Relic agent, LaunchDarkly SDK, observability plugin. The only place the release flag is evaluated. |
| `stage` | FastAPI app. Wall, phone page, console, game state. | Calls the LaunchDarkly REST API and New Relic NerdGraph. Never evaluates the release flag for users. |
| `swarm` | asyncio load generator. | Thousands of synthetic users so the rollout has statistical power. |
| `redis` | Pub/sub and shared state. | Request events, failure mode, game state, leaderboard. |
| `caddy` | Reverse proxy, single origin, HTTPS. | `/api/*` to `shop`, everything else to `stage`. |

Run everything with Docker Compose.

### Data flow

1. A phone or a swarm user calls `POST /api/checkout` on `shop`.
2. `shop` evaluates the release flag inside the New Relic transaction. The agent's hook stamps `feature_flag.*` attributes on the span.
3. `shop` runs the current or new code path. The new path applies the failure mode read from Redis.
4. When the transaction ends, the agent sends the span to New Relic and a copy to LaunchDarkly through the observability plugin.
5. LaunchDarkly turns those traces into `otel.*` metric events. The guarded rollout watches them.
6. `shop` also publishes a small event to Redis for the wall: user key, variation, status, duration, phone or synthetic.
7. `stage` batches those events to the wall over a WebSocket at about 10 Hz.
8. `stage` learns rollout state from LaunchDarkly, and learns of the rollback from LaunchDarkly only.

The dots are driven by the Redis event stream because New Relic queries lag by seconds. The New Relic panel is driven by New Relic. Label each zone for what it is.

## 4. `shop` requirements

- Python 3.12, Flask, gunicorn.
- Packages: `newrelic>=14.0.0`, `launchdarkly-server-sdk>=9.12.0`, `launchdarkly-observability`, `launchdarkly-server-sdk-otel`. Pin exact versions in `requirements.txt`.
- New Relic settings: `NEW_RELIC_LAUNCH_DARKLY_ENABLED=true`, `NEW_RELIC_OPENTELEMETRY_ENABLED=true`. Leave distributed tracing and span events on.
- Start the agent before anything imports `ldclient`. Use `newrelic-admin run-program` or call `newrelic.agent.initialize()` on the first line of the entry point.
- Register `ObservabilityPlugin` with `service_name` and `service_version`.
- Initialize the LaunchDarkly client after gunicorn forks, or run one worker with threads and scale by container.
- Endpoints:
  - `POST /api/checkout`: body carries the user key and whether it is a phone. Evaluates the flag once. Returns variation, status, and duration.
  - `GET /healthz`: no flag evaluation.
- Release flag: `checkout-engine`, string type, variations `v1` and `v2`. Use a string flag because the agent's hook drops the result value when it is falsy.
- Failure mode lives in Redis, not in a second flag. See rule 2 in `CLAUDE.md`.
- Context: start with a multi-context of `user` and `request`. Milestone 0 decides whether that survives.

## 5. `stage` requirements

- FastAPI, uvicorn, Jinja templates, vanilla JavaScript, canvas for the dot grid.
- Pages: `/wall`, `/join`, `/play`, `/console`.
- WebSockets: one for the wall, one for phones.
- Game state machine as in section 2. One round at a time. State in Redis so a restart recovers.
- LaunchDarkly control:
  - Start and stop the guarded rollout through the REST API's Update feature flag endpoint. Look up the exact request shape. Do not guess it.
  - Attach the three `otel.*` metrics with auto rollback on.
  - Use the shortest custom schedule the API accepts. No step may exceed 50% of traffic.
  - Detect state changes with an SDK flag-change listener, then fetch details by REST. Add a slow safety poll. Respect API rate limits.
- New Relic panel: NerdGraph NRQL query every five seconds for P95 duration and error rate, faceted by flag variation.
- QR code: generate server-side as SVG from `PUBLIC_BASE_URL`.
- Console: PIN from `CONSOLE_PIN`. Operator controls for abort, reset, and replay mode.
- Phones: random session key in a cookie, generated nickname from word lists, no free text. Rate-limit per session. Cap concurrent phone sessions.
- Leaderboard: initials, failure type, severity, time to catch, users affected. Three letters only, with a small blocklist.
- Scoring:
  - Time to catch: rollout start to the rollback LaunchDarkly reports.
  - Users affected: distinct users who got at least one bad response on `v2`.
  - Users protected: active users in the round minus users affected.
- Replay mode: record a real round's events and state changes to a file. Play it back on demand with a visible "Recorded run" badge. This is the bad-wifi fallback.

## 6. `swarm` requirements

- asyncio with `httpx`. Stable pool of user keys so dots hold their position.
- Configurable user count and request rate. Start at 3,000 users and tune in Milestone 0.
- Each rollout step needs a minimum number of contexts on the new variation. Size the swarm to clear it at the first step.
- Runs continuously, including in `IDLE`, so the baseline is always warm.

## 7. Visual design

Follow the LaunchDarkly 2026 visual identity.

- Dark mode. Background LD Black `#191919`. Headlines white. Body text Gray 02 `#D1D6D9`.
- Fonts: Sora Bold for display numbers and headlines, Inter for everything else. No other families.
- Accents, used sparingly: Lime `#DDFF46`, Blue `#405BFF`, Pink `#FF35A2`, Orange `#FF9D29`, Cyan `#3DD6F5`, Purple `#A34FDE`.
- Dot colors: current version Gray 04 `#6D6E71`, new and healthy Lime, slow Orange, error Pink, rollback ripple Cyan.
- Define the palette as CSS variables. Use no color outside it. Text contrast at least 4.5:1.
- Logos: never draw or recreate the LaunchDarkly logo, Osmo, or the New Relic logo. Leave two image slots that load files from `stage/static/brand/`. Kevin supplies the official files. Give both logos equal visual weight.
- The wall must read from ten meters. Design for 1920x1080 and 3840x2160.
- The phone page must work on a slow connection and a small screen.

## 8. Configuration

All through environment variables. Ship a `.env.example`. Never commit real values.

| Variable | Purpose |
|---|---|
| `LD_SDK_KEY` | Server-side SDK key for the demo environment |
| `LD_API_TOKEN` | REST API token, scoped to the demo project |
| `LD_PROJECT_KEY`, `LD_ENV_KEY` | Where the flag lives |
| `NEW_RELIC_LICENSE_KEY` | Agent ingest |
| `NEW_RELIC_USER_KEY`, `NEW_RELIC_ACCOUNT_ID` | NerdGraph queries |
| `PUBLIC_BASE_URL` | What the QR code points to |
| `CONSOLE_PIN` | Console access |
| `SWARM_USERS`, `SWARM_RPS` | Load shape |
| `ROUND_TIMEOUT_SECONDS` | When to end a round with no rollback |

Also ship `scripts/setup_ld.py`. It creates the flag, confirms the `user` and `request` context kinds are available for guarded rollouts, and confirms the `otel.*` metrics exist. It must be safe to run twice.

## 9. Milestones

### Milestone 0: spike. Stop and report when done.

Build only a minimal `shop` and `swarm`. Answer these questions with evidence, and write the answers to `docs/spike-results.md`.

1. Do traces from the New Relic agent appear in LaunchDarkly with `feature_flag.key` on a span?
2. Do `otel.http.latency`, `otel.http.5XX`, and `otel.http.error` metric events arrive, attributed to the right flag and variation?
3. Can a guarded rollout be started and stopped through the REST API? What is the shortest schedule it accepts?
4. For each failure mode and severity, how long from rollout start to automatic rollback? Record user count and request rate. Target: 90 seconds or less.
5. Does the multi-context of `user` and `request` work with the agent's hook? If not, fall back to a `user` context and the average latency metric analyzed by user.
6. Does evaluating a second flag in the same transaction overwrite the first flag's attributes?
7. Which attribute names does New Relic expose for faceting by variation, HTTP status, and duration?
8. What does one hour of swarm traffic cost in New Relic ingest and LaunchDarkly observability volume?

If question 1 or 2 fails, stop. Report to Kevin with what you saw. The documented alternative is custom metrics built from traces. Do not switch to `track()` events.

If question 4 misses the target, report the numbers before building the game loop.

### Milestone 1: service and traffic

`shop`, `swarm`, Redis, Caddy, Compose, `setup_ld.py`. Done when a manual guarded rollout in the LaunchDarkly UI rolls back on each failure mode.

### Milestone 2: wall and rollout control

`stage` with the wall, live dots, and API-driven rollout start and stop. Done when one command runs a full round and the wall shows it.

### Milestone 3: phones

`/join`, `/play`, QR code, phone dots on the wall. Done when 50 simulated phone sessions join and see their own state change through a round.

### Milestone 4: game loop

Console, state machine, scoring, leaderboard, timeout handling. Done when ten rounds run back to back with no manual cleanup.

### Milestone 5: New Relic panel and links

NerdGraph panel, plus operator links that open the flag's Monitoring tab in LaunchDarkly and the matching traces in New Relic. Done when the panel's numbers match what New Relic's own UI shows.

### Milestone 6: conference hardening

Replay mode, restart recovery, `docs/runbook.md` for booth staff, a four-hour soak test. Done when the soak test passes with no stuck rounds.

## 10. Known facts and open assumptions

**Confirmed from the docs**

- The integration is a preview in `newrelic` 14.0.0 and later, off by default, Python only.
- It needs Python 3.10 or higher, SDK 9.12.0 or later, the observability plugin, and observability enabled on the LaunchDarkly project.
- The agent sends traces only. No New Relic metrics or logs reach LaunchDarkly.
- Flag evaluations outside a New Relic transaction add nothing to any span.
- The agent must start before the SDK `Config` is created.
- The hook drops `feature_flag.result.value` when the value is falsy.
- Guarded rollouts can be created through the REST API. Each step needs a minimum number of contexts. No step may exceed 50%.
- Percentile metrics cannot have their analysis unit changed.

**Not confirmed. Milestone 0 settles these.**

- That autogenerated metrics populate from New Relic-originated spans. An internal note from late August listed this as untested.
- How fast a regression is detected at conference traffic levels.
- The exact REST request shape and the minimum schedule length.
- Multi-context behavior with the agent's hook.
- New Relic attribute names for NRQL.

## 11. Out of scope

- Java, Go, or any other agent.
- Packaging for Demo Depot. Keep the Compose setup clean so this is easy later.
- Real payments, real user data, accounts, or logins.
- Using New Relic alerts or NRQL results as rollout metrics. The product does not support it.

## 12. References

- LaunchDarkly: https://launchdarkly.com/docs/sdk/observability/python-new-relic
- New Relic: https://docs.newrelic.com/docs/apm/agents/python-agent/supported-features/launchdarkly-release-observability/
- Autogenerated metrics: https://launchdarkly.com/docs/home/metrics/autogen/opentelemetry
- Creating guarded rollouts: https://launchdarkly.com/docs/home/releases/creating-guarded-rollouts
- Guarded rollout agent skill: https://github.com/launchdarkly/ai-tooling/tree/main/skills/feature-flags/launchdarkly-guarded-rollout
- Full docs index for lookups: https://launchdarkly.com/docs/llms.txt
