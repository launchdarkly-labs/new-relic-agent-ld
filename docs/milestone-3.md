# Milestone 3: phones

Status on 2026-12-01: **done.** Fifty simulated phone sessions joined and saw their own state
change through a round, three times in a row.

## What is in place

| Piece | What it does |
|---|---|
| `/join` | Creates a session, sets the cookie, and redirects to `/play`. Shows "The rollout is full" when the cap is reached. |
| `/play` | The phone page. One HTML file with inline CSS and script. No input fields. |
| `POST /play/order` | Places one order for the session's user and returns fast, slow, or failed, the version, and the round status. |
| `/ws/play` | Pushes the round status to phones once a second. |
| `/qr.svg` | QR code for `PUBLIC_BASE_URL/join`, drawn server-side as SVG in palette colors. |
| `stage/phones.py` | Sessions, nicknames, the per-session rate limit, and the cap. |
| Wall | Footer with the QR code and join URL. Phones get a white ring in the grid, and a "Phones in the room" strip shows nicknames with each phone's live state. |
| `scripts/sim_phones.py` | `make sim-phones PHONES=50`. Joins through the public HTTPS origin and plays through a round. |

## What a phone is

- A random 32-character token in an `HttpOnly`, `SameSite=Lax` cookie, marked `Secure` over HTTPS.
- A separate random user key such as `phone-b4bb0d059f8d`. This is the key the flag is evaluated
  for. The cookie token never leaves stage.
- A nickname made from two fixed word lists, 40 adjectives and 40 animals, such as "Steady Koala".

That is all that is stored, in Redis, for three hours:

```json
{"key": "phone-b4bb0d059f8d", "nick": "Steady Koala"}
```

No IP address is read or kept, the access log is off, and the phone page has no text input
(CLAUDE.md rule 9).

## Where this differs from the spec

**Phones order through stage, not straight to shop.** The spec's data flow has the phone call
`POST /api/checkout` on shop. Here the phone calls `POST /play/order` on stage, and stage calls
shop with the session's user key. Reasons:

- The spec also asks stage to rate-limit each session and cap sessions. Neither is possible if
  phones talk to shop directly.
- The user key comes from the session, so a phone cannot pick or forge a key.

The request still becomes a New Relic transaction in shop with one flag evaluation for that
user, so the telemetry path the demo is about is unchanged. `/api/checkout` is still reachable
through Caddy for the swarm's own use and for testing. Say if you would rather phones call shop
directly.

**Nicknames are in a strip, not beside each dot.** With 3,000 dots, a label next to a dot is a
few pixels tall. Each phone keeps its white ring in the grid, and the strip below the grid shows
nicknames at a readable size. Phones on the new version or with a bad order are listed first,
and the rest rotate through every four seconds.

## Verified live on 2026-12-01

`make sim-phones PHONES=50`, through Caddy over HTTPS, with a 5XX severity 3 round started
twelve seconds in. Run three times.

| Check | Run 1 | Run 2 | Run 3 |
|---|---|---|---|
| Phones joined | 50 | 50 | 50 |
| Distinct nicknames | 50 | 50 | 50 |
| Cookies marked Secure | 50 | 50 | 50 |
| Saw the release rolling out | 50 | 50 | 50 |
| Saw LaunchDarkly's rollback | 50 | 50 | 50 |
| Were on the new version | 17 | 8 | 2 |
| Saw a failed order | 17 | 8 | 2 |
| Ended back on the current version | 17 | 8 | 2 |
| Orders answered | 1,871 | about 1,870 | 1,875 |
| Errors | none | none | none |

One phone's view in run 1, "Quick Ocelot": fast on the current version, then the release rolled
out, then three fast orders on the new version, two failed orders, then LaunchDarkly's rollback
and fast orders on the current version again.

How many phones land on the new version varies with how far the rollout gets before the
rollback. Every phone sees the round status change either way.

A real browser page, emulated as a 390-pixel phone on a throttled Slow 3G connection, joined,
got a nickname, placed orders, and showed "A release is rolling out" and then "LaunchDarkly
rolled it back".

Unit tests: 61 passing. The 13 new ones cover the cookie flags, the no-input page, the rate
limit, the cap, outcome mapping, the wall ring list ignoring keys without a session, and the QR
code.

## Found and fixed during testing

- **Stale status on slow connections.** A delayed order response could overwrite a newer
  "rolled back" status from the WebSocket. The phone now takes round status from the WebSocket
  while it is connected, and from order responses only when it is not.
- **Unreadable nicknames.** The first version drew 50 labels in one row of the grid. Replaced by
  the strip.

## Things to know

- **Set `PUBLIC_BASE_URL` before the event.** The QR code and the printed URL come from it. It is
  `https://demo.example.com` in `.env` today, so the wall currently shows `demo.example.com/join`.
- **Limits.** `PHONE_MAX_SESSIONS` defaults to 200 active phones. A phone counts as active for
  30 seconds after its last order. Orders are limited to one per 1.5 seconds per session.
- **QR size.** The code is 12.5% of the wall's height. That reads from a few meters. An attract
  screen with a large QR code in `IDLE` belongs with the game loop in Milestone 4.
- **After a stage restart** phone sessions survive, since they are in Redis. Rings and nicknames
  reappear on each phone's next order.
