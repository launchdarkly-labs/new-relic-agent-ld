# CLAUDE.md

## What this repo is

"Break the Release": a conference demo for LaunchDarkly and New Relic. An attendee ships a bad release, a wall of dots shows the impact, and a LaunchDarkly guarded rollout rolls it back using telemetry from the New Relic Python agent. Attendees join from their phones with a QR code.

The full build spec is `SPEC.md`. Read it before writing code. Work through its milestones in order.

## Rules that must not be broken

1. **Agent first.** The New Relic agent must start before any module imports `ldclient`. If the order is wrong, the agent's hook is never added and the demo silently stops working.
2. **One flag evaluation per transaction in `shop`.** Evaluate `checkout-engine` once per request and nothing else. The hook writes `feature_flag.*` attributes on the active span, and a second evaluation may overwrite them. Failure mode comes from Redis, never from a flag.
3. **Evaluate inside a New Relic transaction.** Evaluations outside one add nothing to any span.
4. **No `track()` fallback.** Guarded rollout metrics must come from spans the New Relic agent forwards. If that path does not work, stop and tell Kevin. Do not quietly swap in custom events or an OpenTelemetry sidecar.
5. **Never fake the rollback.** The wall shows a rollback only when LaunchDarkly reports one. The timer stops on LaunchDarkly's event. Replay mode always shows a "Recorded run" badge.
6. **Stop after Milestone 0.** Write `docs/spike-results.md` and wait for Kevin before going further.
7. **Do not guess API shapes.** For the LaunchDarkly REST API, NerdGraph, and agent settings, read the current docs or the `launchdarkly-guarded-rollout` agent skill. Both integrations are previews and may have changed.
8. **No secrets in the repo.** Keys live in `.env`, which is git-ignored. Keep `.env.example` current.
9. **No personal data.** Random session keys, generated nicknames, no free-text input from phones, no IP addresses in contexts.
10. **Do not draw logos.** Load official logo files from `stage/static/brand/`. Never recreate the LaunchDarkly logo, Osmo, or the New Relic logo.

## Stack

- Python 3.12 everywhere.
- `shop`: Flask, gunicorn, `newrelic`, `launchdarkly-server-sdk`, `launchdarkly-observability`.
- `stage`: FastAPI, uvicorn, Jinja, vanilla JavaScript, canvas. No Node, no bundler.
- `swarm`: asyncio and `httpx`.
- Redis, Caddy, Docker Compose.

## Layout

```
shop/        service under release (the only New Relic-instrumented, flag-evaluating service)
stage/       wall, phone page, console, game state, LaunchDarkly and New Relic API clients
swarm/       synthetic traffic
caddy/       Caddyfile for the single HTTPS origin
scripts/     setup_ld.py, failure.py, spike scripts, calibration
docs/        spike-results.md, runbook.md
SPEC.md
CLAUDE.md
docker-compose.yml
.env.example
```

## Commands

Create these as you build, and keep this list accurate.

- `make up`: start everything with Compose
- `make down`: stop everything
- `make setup`: run `scripts/setup_ld.py`
- `make test`: unit tests
- `make failure FAILURE=latency SEVERITY=2`: set the failure mode in Redis; `make failure-show`, `make failure-clear`
- `make caddy-validate`: check the Caddyfile
- `make round FAILURE=latency SEVERITY=2`: run one full round through stage; `make round-abort` stops it
- `make replay`: play the newest recorded round on the wall; `make replay-stop` returns to live
- `make leaderboard-clear`: remove every leaderboard entry
- `make ten-rounds`: ten rounds back to back through the console path, checking cleanup after each
- `make sim-phones PHONES=50`: simulated phones join over HTTPS and play through one round
- `make spike-round FAILURE=latency SEVERITY=2`: Milestone 0 script, one release straight through the REST API
- `make soak`: four-hour soak test; `make soak HOURS=0.25` for a quick run
- `make lint`: `ruff format` and `ruff check`
- `make spike-local`: offline proof of the agent hook's behaviour
- `make spike-nrql`: New Relic queries for attribute names and cost
- `make spike-schedule`: probe the shortest release step
- `make spike-matrix`: run every failure mode and severity, resetting the rule between rounds

## Conventions

- Pin exact package versions. Pick versions at least two weeks old, except where the spec sets a minimum.
- Type hints on all functions. Format with `ruff format`. Lint with `ruff check`.
- Tests with `pytest`. Mock LaunchDarkly and New Relic APIs in unit tests. Integration tests against real services are opt-in through an environment variable.
- Structured JSON logs. Log every game state change and every LaunchDarkly API call with its response status.
- Configuration only through environment variables. No hardcoded keys, project names, or URLs.
- Small commits, one concern each. Commit messages say what changed and why.

## Design

- LaunchDarkly 2026 visual identity. Dark mode, LD Black `#191919` background.
- Sora Bold for display text, Inter for the rest. No other fonts.
- Palette as CSS variables, listed in `SPEC.md` section 7. No colors outside it.
- Text contrast at least 4.5:1.
- The wall must be readable from ten meters. The phone page must work on a poor connection.

## Copy

- Plain words and short sentences on every screen.
- Product names: "LaunchDarkly", "New Relic", "guarded rollout". Sentence case for headings and buttons.
- Label each wall zone by its true data source.

## When something is unclear

- If the spec and the docs disagree, the docs win. Note the difference in `docs/spike-results.md`.
- If a preview feature behaves differently from the docs, record what you saw and tell Kevin.
- If a rule above blocks progress, stop and ask. Do not work around it.
