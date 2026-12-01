# Milestone 6: conference hardening

Status on 2026-12-01: **done, with the soak cut from four hours to two on Kevin's decision.**
The two-hour soak passed with no stuck rounds.

`SPEC.md` asks for a four-hour soak. Kevin judged that one to two hours is enough for a demo
that is not a production workload, and the run was stopped at the two-hour mark. Nothing here
should be read as a four-hour pass.

## What is in place

| Piece | What it does |
|---|---|
| Replay mode | Records every real round and plays the newest rollback back on demand. |
| Recorded run badge | Orange frame, a badge with the recording time, and "(recorded)" after every data-source label, for the whole replay. |
| Watchdog | Picks a round back up if whatever was driving it stops. |
| Startup cleanup | With no round in progress, stops any release left running and clears the failure mode. |
| LaunchDarkly outage exit | Past the time limit plus a grace period, the round ends as "LaunchDarkly did not answer" with the failure off. It never claims a rollback. |
| `docs/runbook.md` | Plain-language guide for booth staff. |
| `make soak` | Rounds back to back for hours, with phones playing and stage restarted mid-round. |

## Replay mode and rule 5

Rule 5 in `CLAUDE.md`: replay mode always shows a "Recorded run" badge.

- Every message sent during a replay carries a `replay` marker. Live messages carry `replay: null`.
- The wall shows the badge whenever the marker is present, and only then. A unit test checks
  that every replayed message has it.
- A replay sends nothing to LaunchDarkly, New Relic, or shop, and does not change the
  leaderboard. A live round cannot be started while one plays.
- Phones show "The wall is showing a recorded run" and "Not live".
- A wall that connects in the middle of a replay gets the replay's dots and the badge.

Checked live: a real bad deploy round was recorded to a 400 KB file and played back. The badge
was on for every phase of it. When the recording ended the wall returned to live data with the
badge gone.

## Restart recovery

| Situation | What happens | How it was checked |
|---|---|---|
| stage restarts during a rollout | Comes back in `ROLLING` and follows the release to its result | Seven times live: three in the trial, four in the soak |
| stage restarts and has lost its state | Finds the release still running at LaunchDarkly, stops it, puts the rule on `v1`, clears the failure mode | Live, by deleting the saved state while stage was stopped |
| stage restarts during the countdown | Returns to idle. The attendee picks again. | Unit test |
| The task following a release dies | The watchdog starts a new one within five seconds | Unit test |
| LaunchDarkly stops answering | The round ends without claiming a rollback, and the failure is turned off | Unit test |
| A release is left over from an earlier round | It is stopped before the next round starts | Unit test |
| The whole stack goes down and up | Leaderboard, recordings, and phone sessions are still there | Live, in Milestone 4 and again here |

## The soak

`make soak`, started at 21:57 UTC and stopped at 23:57 UTC.

- 3,000 swarm users at 150 requests per second, plus ten simulated phones ordering throughout.
- Rounds chosen at random: 85% a bad release at a random level, 15% a good release.
- Each round armed through the console's API path, with the five-second countdown.
- stage restarted eight seconds into the rollout on every twentieth round.
- A round counts as stuck if it has no result in eight minutes or is not idle two and a half
  minutes after that.
- After every round: stage idle, failure mode cleared, no active release, rule on `v1`.

| | |
|---|---|
| Rounds completed | 87 |
| Stuck rounds | 0 |
| Cleanup failures | 0 |
| Unexpected results | 0 |
| Rolled back by LaunchDarkly | 71 of 71 bad releases |
| Shipped | 16 of 16 good releases |
| Mid-round restarts survived | 4 of 4 |
| Errors in stage's log | 0 |

Time to rollback, in seconds:

| Failure | Rounds | Fastest | Median | Slowest |
|---|---|---|---|---|
| Slow query | 19 | 17.6 | 21.1 | 31.1 |
| Bad deploy | 30 | 17.5 | 27.8 | 50.4 |
| Unhandled exception | 22 | 19.0 | 28.0 | 41.7 |
| All | 71 | 17.5 | 26.0 | 50.4 |

No rollback took longer than 60 seconds. The four rounds with a restart were caught in 27.4,
47.1, 26.0, and 41.7 seconds. Good releases took 128 to 203 seconds, median 162.

Memory, start to round 80:

| Service | Start | Round 80 |
|---|---|---|
| stage | 71 MB | 74 MB |
| shop | 278 MB | 297 MB |
| redis | 12 MB | 12 MB |
| swarm | 29 MB | 31 MB |
| caddy | 94 MB | 95 MB |

stage and redis are flat. shop grew about 20 MB, or 7%, over two hours. That is small, and it
was not followed for longer.

After the run the final state passed the same four checks, and the leaderboard held its
maximum of 50 entries, since cleared.

### What the soak did not measure

- **Phone errors.** The script reports them in its closing summary, and a run stopped by hand
  does not print one. In the 12-minute trial the ten phones saw 40 failed orders in total, all
  while stage was being restarted on purpose, and recovered each time.
- **The last round in flight** when the script was stopped is not in the log. stage finished
  it and returned to idle 15 seconds later.
- **Anything past two hours.**

### The trial that failed first

A 12-minute trial ran before the soak. The first attempt reported most rounds as stuck. The
cause was the soak script, not the demo: after restarting stage it reused a dead connection,
took the error for a stuck round, and pressed reset on a healthy one. stage's own log showed it
resuming correctly each time. The script now opens a connection per call and waits out a
restart. The second trial passed: ten rounds, none stuck, three restarts survived.

## Tests

104 unit tests pass. The 16 added in this milestone cover the recorder, the player, replay
through the API, the wall's badge, the watchdog, startup cleanup, a silent LaunchDarkly, and
leftover releases.

## Things to know

- **Record a round before the event.** Replay needs at least one recorded rollback. Step 5 of
  "Before the event" in the runbook makes one. Recordings live in a Compose volume, and the
  newest twelve are kept.
- **shop's log is noisy by design.** The Unhandled exception round prints a traceback for every
  failed request. The soak produced about 4,400.
- **The flag's history is long now.** Today's runs added well over a hundred releases to
  `checkout-engine`. That is harmless, and LaunchDarkly drops releases from its list after 90 days.
- **One real hiccup was seen and absorbed.** During the first trial, a cleanup step logged
  "Temporary failure in name resolution" from inside the stage container. The round still
  returned to idle, and the next round's start cleaned up as designed.
