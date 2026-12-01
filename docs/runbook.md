# Booth runbook

For the people running "Break the Release" at the booth. You do not need to read the code.

## What the demo is

An attendee picks a bad release on the tablet and ships it. A wall of dots shows who gets hurt.
LaunchDarkly notices from New Relic's telemetry and rolls the release back, usually in 20 to 40
seconds. Attendees can scan a QR code and become one of the dots.

Three screens:

| Screen | Address | Who uses it |
|---|---|---|
| The wall | `https://YOUR-HOST/wall` | The big display. Nobody touches it. |
| The console | `https://YOUR-HOST/console` | The tablet. Needs the PIN. |
| The phone page | The QR code on the wall | Attendees. |

## Before the event

Do these once, on the machine that will run the demo.

1. **Fill in `.env`.** Copy `.env.example` to `.env`. You need the LaunchDarkly SDK key and API
   token, the New Relic license key, user key, and account ID, and a console PIN.
2. **Set the public address.** `SITE_ADDRESS` is the hostname, and `PUBLIC_BASE_URL` is the full
   `https://` address. The QR code is built from `PUBLIC_BASE_URL`. Phones must be able to reach
   it, so it has to be a real hostname with DNS pointing at this machine, not `localhost`.
3. **Add the logos.** Put `launchdarkly.svg` and `newrelic.svg` in `stage/static/brand/`.
   Without them the wall shows the names as text.
4. **Run `make setup`.** It creates the flag, the rule, and the metrics in LaunchDarkly. It is
   safe to run again.
5. **Run `make up`**, wait two minutes, then **`make round FAILURE=latency SEVERITY=2`**. The
   wall should show a rollback. This also records a round for replay mode.
6. **Sign in to LaunchDarkly and New Relic** in the tablet's browser, so the console's links open.
7. **Run `make leaderboard-clear`** to remove your test entry.

## Starting and stopping

| To do this | Run this |
|---|---|
| Start everything | `make up` |
| Stop everything | `make down` |
| See if it is healthy | `docker compose ps`. All five services should say "healthy" or "Up". |

After `make up`, give it two minutes before the first round. LaunchDarkly needs to see normal
traffic first, or it refuses to start a rollout.

The leaderboard, recorded rounds, and phone sessions survive `make down`.

**Stop the demo when the booth is unattended.** While it runs it sends about 6.4 million spans
an hour to LaunchDarkly and about 0.3 GB an hour to New Relic.

## Running a round

1. On the tablet, open the console and enter the PIN.
2. The attendee picks what to ship: **Slow query**, **Bad deploy**, **Unhandled exception**, or
   **Good release**.
3. For the three bad ones, they pick how bad: **Mild**, **Bad**, or **Terrible**.
4. They set three initials with the arrow buttons.
5. They press **Ship it**. The wall counts down from five.

Then watch the wall:

- **Lime dots** are users on the new version. **Orange** is slow, **pink** is an error.
- **Left panel:** what LaunchDarkly says about the rollout.
- **Right panel:** what New Relic measured for each version over the last 30 seconds.
- **Top:** seconds since the rollout started, users affected, users protected.
- When LaunchDarkly rolls back, a cyan ring sweeps the wall and the timer stops.

A bad round takes about 70 seconds from Ship it to ready again. A good release takes about
two and a half minutes, because it has to pass all three steps.

Only rounds that LaunchDarkly rolled back go on the leaderboard. It ranks by users affected.

## What to say

- "The signal that triggered this rollback came from the New Relic Python agent."
- The dots are real requests. The rollback is LaunchDarkly's own decision. Nothing on the wall
  is scripted, unless the orange "Recorded run" badge is showing.
- The New Relic panel usually shows the problem a few seconds before LaunchDarkly rolls back.

## Operator buttons on the console

| Button | When to use it | What it does |
|---|---|---|
| **Abort round** | The attendee walked away, or a round is dragging | Cancels a countdown, or has LaunchDarkly roll the release back. The wall says "Round ended by operator". It does not score. |
| **Reset** | Something looks wrong and you want a clean start | Stops whatever is running, turns the failure off, and puts the flag back. Safe to press at any time. |
| **Play recorded run** | The wifi is down, or LaunchDarkly or New Relic is unreachable | Plays the last recorded rollback on the wall. See below. |
| **Clear leaderboard** | Start of each day, or if something rude got through | Removes every entry. |

## If the network fails: replay mode

Press **Play recorded run**. The wall plays a real round that was recorded earlier.

- The wall shows an orange frame and a **Recorded run** badge the whole time, with the date it
  was recorded. Every data label says "(recorded)". Say so to the audience too.
- Phones show "The wall is showing a recorded run".
- You cannot start a live round while a replay plays. Press **Stop replay**, or let it finish.
- Nothing is sent to LaunchDarkly or New Relic, and the leaderboard does not change.

It needs at least one recorded rollback. Step 5 of "Before the event" makes one.

## Troubleshooting

| What you see | What to do |
|---|---|
| Wall says "Reconnecting" in the top right | The wall lost the demo machine. Check the machine and its network. The wall reconnects by itself. |
| Console says "Wrong PIN" | Check `CONSOLE_PIN` in `.env`. After changing it, run `make up` again. |
| Ship it does nothing, console says "LaunchDarkly did not start the release" | Usually too soon after `make up`. Wait two minutes and try again. If it keeps happening, run `make setup`. |
| A round has run a long time with no rollback | Press **Abort round**. After ten minutes the demo does this by itself. |
| Wall says "Round ended. LaunchDarkly did not answer." | LaunchDarkly was unreachable. The failure is already turned off. Use replay mode until the network is back. |
| New Relic panel says "New Relic did not answer" | The rest of the demo still works. Check the network and the New Relic keys. |
| New Relic panel says "No traffic" for the new version | Normal when no rollout is running. |
| Phones say "The rollout is full" | 200 phones are playing. They get in as others leave. |
| A phone shows "Weak connection, trying again" | It retries by itself. |
| The QR code opens the wrong address | Fix `PUBLIC_BASE_URL` in `.env`, then `make up`. |
| Everything is confused | Press **Reset**. If that does not help: `make down`, `make up`, wait two minutes. |

Restarting is safe. If the demo machine or any part of it restarts mid-round, the round is
picked back up, or cleaned up, when it comes back.

## Checking it yourself

| Command | What it tells you |
|---|---|
| `make round FAILURE=5xx SEVERITY=3` | Runs one round and prints the result. |
| `make ten-rounds` | Ten rounds in a row, checking the cleanup after each. About 12 minutes. |
| `make sim-phones PHONES=50` | Fifty pretend phones join and play through a round. |
| `make soak HOURS=0.25` | A 15-minute endurance run. `make soak` is the full four hours. |
| `docker compose logs stage --tail 50` | What the demo's brain has been doing. |

## Known limits

- **New Relic's numbers are a sample.** The panel says "sampled requests". Early in a round the
  new version has few samples, so its numbers jump around.
- **Bad deploy and Unhandled exception look alike to LaunchDarkly.** Either can be reported as
  "HTTP error rate" or "HTTP 5XX rate". The wall shows whichever LaunchDarkly names.
- **Dots turn gray gradually after a rollback.** Each dot changes on that user's next request,
  which can take up to 20 seconds.
- **The wall is built for a 16:9 display** at 1920 by 1080 or 3840 by 2160.
