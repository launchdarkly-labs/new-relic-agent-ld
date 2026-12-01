# Milestone 4: game loop

Status on 2026-12-01: **done.** Ten rounds ran back to back with no manual cleanup, followed by
an operator abort that also cleaned up after itself.

## What is in place

| Piece | What it does |
|---|---|
| State machine | `IDLE`, `ARMED`, `ROLLING`, then `CAUGHT`, `SHIPPED`, or `TIMEOUT`, then `RESETTING`, then `IDLE`. One round at a time. State is in Redis. |
| `/console` | The tablet page. PIN gate, four choices, three levels, arcade initials picked with buttons, and operator controls. |
| Countdown | `ARMED` lasts five seconds. Nothing is broken and nothing is started at LaunchDarkly until it ends. |
| Scoring | Time to catch is LaunchDarkly's `endedAt` minus `startedAt`. Users affected and protected come from the shop event stream. |
| Leaderboard | Initials, what was shipped, level, time to catch, users affected. Stored in Redis, top three on the wall, top ten on the console. |
| Operator controls | Abort, reset, and clear leaderboard. Replay mode is a disabled button until Milestone 6. |
| Wall | Attract screen with a large QR code while idle, a countdown while armed, the player's initials during a round, and the leaderboard in the footer. |
| Redis | Now has a volume and append-only persistence, so the leaderboard survives `make down`. |

## The console

- **Choices.** Slow query, Bad deploy, Unhandled exception, Good release. The three bad choices
  take a level: Mild, Bad, or Terrible.
- **Initials.** Three letters, each set with up and down buttons. There is no text field for
  the attendee. The server accepts only `A` to `Z` and refuses a short blocklist.
- **Ship it** arms the round. The wall shows "ABC is about to ship" and counts down.
- **Abort** cancels a countdown, or has LaunchDarkly roll back a running release. The wall then
  says "Round ended by operator" and the round does not score.
- **Reset** stops whatever is running, clears the failure mode, puts the rule back on `v1`, and
  returns to idle.
- **The PIN** is typed by the operator and kept in the browser tab's session storage. Every
  action sends it. The page itself contains nothing secret.

## Leaderboard rules

- Only rounds that LaunchDarkly rolled back for a regression go on the board. Shipped rounds,
  aborted rounds, and rounds with no initials do not.
- **Order: most users affected first, then the longer time to catch.** The attendee is the one
  breaking the release, so the "high score" is the release that hurt the most users before
  LaunchDarkly caught it. This is a judgment call. The other reading is fastest catch first,
  which flatters the rollback instead of the player. It is one function,
  `leaderboard_sort_key` in `stage/rounds.py`, if you want it flipped.

## Verified live on 2026-12-01

`make ten-rounds`: each round armed through the console's API path, with a five-second
countdown. After each round the script checked that stage was idle, the failure mode was gone
from Redis, LaunchDarkly had no active release, and the rule served `v1`.

| # | Shipped | Level | Result | Seconds | Metric that regressed | Affected | Protected | Cleanup |
|---|---|---|---|---|---|---|---|---|
| 1 | Bad deploy | 3 | Caught | 24.6 | HTTP error rate | 219 | 2,781 | clean |
| 2 | Slow query | 2 | Caught | 23.7 | Request latency | 297 | 2,703 | clean |
| 3 | Unhandled exception | 3 | Caught | 19.6 | HTTP error rate | 198 | 2,715 | clean |
| 4 | Good release | | Shipped | 135.3 | none | 0 | 3,000 | clean |
| 5 | Bad deploy | 1 | Caught | 36.4 | HTTP error rate | 74 | 2,926 | clean |
| 6 | Slow query | 3 | Caught | 30.5 | Request latency | 271 | 2,067 | clean |
| 7 | Unhandled exception | 1 | Caught | 41.8 | HTTP 5XX rate | 85 | 2,915 | clean |
| 8 | Slow query | 1 | Caught | 20.6 | Request latency | 6 | 2,994 | clean |
| 9 | Bad deploy | 2 | Caught | 21.0 | HTTP 5XX rate | 103 | 2,897 | clean |
| 10 | Unhandled exception | 2 | Caught | 21.4 | HTTP 5XX rate | 93 | 2,907 | clean |

Ten of ten passed in 11.7 minutes. Every round went `ARMED`, `ROLLING`, result, `RESETTING`,
`IDLE`.

Then the abort check: a good release was armed, left to roll for six seconds, and aborted.
LaunchDarkly reported `reverted_manual`, the wall phase was `TIMEOUT` with "Round ended by
operator", and the same four cleanup checks passed.

Also checked:

- **The console page in a browser**, against a local stand-in with a fake LaunchDarkly
  (`scripts/console_demo.py`, PIN 1111) so the real PIN did not have to be read. Wrong PIN
  refused. Ship disabled until a choice and level are picked. A full round from countdown to
  leaderboard row. Blocked initials refused with "Pick different initials". Abort during the
  countdown cancelled with nothing started.
- **Persistence.** One scored round, then `make down` and `make up`. The leaderboard entry was
  still there.

Unit tests: 76 passing. The 15 new ones cover initials and the blocklist, the countdown, abort
while armed, a failed start after the countdown, scoring, which rounds score, ordering, operator
reset, restart while armed, and the PIN on every new endpoint.

## Found and fixed during testing

- The wall header said "HKN shipped a slow query" during the countdown, before anything had
  shipped, and the LaunchDarkly panel said "Starting". Both now wait for the release to start.
- The console kept showing "Rolled back by LaunchDarkly" after returning to idle.
- Redis had no volume, so `make down` would have wiped a real leaderboard.

## Things to know

- **Good releases take about two minutes.** Three 30-second steps plus LaunchDarkly's own
  pacing came to 135 seconds here. Shorter steps are accepted by the API but were not tried
  with a healthy release. `ROUND_STEPS` sets them.
- **A full bad round is about 70 seconds** end to end: 5 for the countdown, 20 to 40 to catch,
  12 holding the result, 8 cooling down.
- **The leaderboard is empty now.** I cleared my test entries. `make leaderboard-clear` or the
  console button does the same.
- **Timeout was tested through the abort path and in unit tests**, not by waiting out a real
  ten-minute `ROUND_TIMEOUT_SECONDS`.
- **`scripts/console_demo.py`** is a development aid. It touches no real service.
