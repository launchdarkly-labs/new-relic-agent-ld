"""Simulate phones for Milestone 3.

Each simulated phone joins through the public origin, keeps its session cookie, and places an
order every two seconds, exactly as the phone page does. Partway through, the script starts a
round through stage's admin API. It then reports what each phone saw.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections import Counter

import httpx


async def phone(base: str, index: int, stop_at: float, out: list[dict]) -> None:
    record: dict = {"index": index, "joined": False, "nick": None, "seen": [], "errors": Counter()}
    out.append(record)
    async with httpx.AsyncClient(
        base_url=base, verify=False, follow_redirects=True, timeout=10.0
    ) as c:
        try:
            page = await c.get("/join")
        except httpx.HTTPError as exc:
            record["errors"][type(exc).__name__] += 1
            return
        match = re.search(r'id="nick">([^<]+)<', page.text)
        if page.status_code != 200 or not match:
            record["errors"][f"join:{page.status_code}"] += 1
            return
        record["joined"] = True
        record["nick"] = match.group(1)
        cookie = next((ck for ck in c.cookies.jar if ck.name == "btr_session"), None)
        record["cookie_secure"] = bool(cookie and cookie.secure)
        await asyncio.sleep(2.0 * (index % 10) / 10)  # spread phones across the interval
        while time.time() < stop_at:
            started = time.time()
            try:
                r = await c.post("/play/order")
                if r.status_code == 200:
                    d = r.json()
                    record["seen"].append((d["round"]["phase"], d["variation"], d["outcome"]))
                else:
                    record["errors"][f"order:{r.status_code}"] += 1
            except httpx.HTTPError as exc:
                record["errors"][type(exc).__name__] += 1
            await asyncio.sleep(max(0.0, 2.0 - (time.time() - started)))


async def main_async(args: argparse.Namespace) -> int:
    pin = os.environ.get("CONSOLE_PIN", "")
    stop_at = time.time() + args.seconds
    out: list[dict] = []
    tasks = [asyncio.create_task(phone(args.base, i, stop_at, out)) for i in range(args.phones)]
    round_start: dict = {}
    if args.failure:
        await asyncio.sleep(args.warmup)
        async with httpx.AsyncClient(base_url=args.stage, timeout=30.0) as admin:
            r = await admin.post(
                "/admin/round/start",
                json={"failure": args.failure, "severity": args.severity},
                headers={"X-Console-Pin": pin},
            )
            round_start = {"status": r.status_code, "phase": r.json().get("round", {}).get("phase")}
    await asyncio.gather(*tasks)

    joined = [r for r in out if r["joined"]]
    nicks = [r["nick"] for r in joined]

    def saw(record: dict, test) -> bool:  # noqa: ANN001
        return any(test(s) for s in record["seen"])

    saw_rolling = [r for r in joined if saw(r, lambda s: s[0] == "ROLLING")]
    saw_caught = [r for r in joined if saw(r, lambda s: s[0] == "CAUGHT")]
    on_v2 = [r for r in joined if saw(r, lambda s: s[1] == "v2")]
    bad = [r for r in joined if saw(r, lambda s: s[2] in ("failed", "slow"))]
    back_on_v1 = [r for r in on_v2 if r["seen"] and r["seen"][-1][1] == "v1"]
    errors: Counter = Counter()
    for r in out:
        errors.update(r["errors"])
    phases = Counter(s[0] for r in joined for s in r["seen"])
    summary = {
        "phones": args.phones,
        "joined": len(joined),
        "distinct_nicknames": len(set(nicks)),
        "cookies_marked_secure": sum(1 for r in joined if r.get("cookie_secure")),
        "orders_answered": sum(len(r["seen"]) for r in joined),
        "round_start": round_start,
        "saw_rolling": len(saw_rolling),
        "saw_rollback": len(saw_caught),
        "were_on_new_version": len(on_v2),
        "saw_a_bad_order": len(bad),
        "ended_back_on_current_version": len(back_on_v1),
        "order_responses_by_phase": dict(phases),
        "errors": dict(errors),
        "sample_nicknames": sorted(nicks)[:6],
    }
    print(json.dumps(summary, indent=2))
    example = next((r for r in on_v2), None)
    if example:
        compact = []
        for s in example["seen"]:
            if not compact or compact[-1][0] != s:
                compact.append([s, 1])
            else:
                compact[-1][1] += 1
        print(json.dumps({"one_phone": example["nick"], "timeline": compact}))
    ok = len(joined) == args.phones
    if args.failure:
        ok = ok and len(saw_rolling) == len(joined) and len(saw_caught) == len(joined)
    return 0 if ok else 1


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--base", default=os.environ.get("SIM_BASE_URL", "https://localhost"))
    p.add_argument("--stage", default=os.environ.get("STAGE_URL", "http://127.0.0.1:8000"))
    p.add_argument("--phones", type=int, default=50)
    p.add_argument("--seconds", type=float, default=75.0)
    p.add_argument("--warmup", type=float, default=12.0)
    p.add_argument("--failure", default="5xx", help="empty string to skip starting a round")
    p.add_argument("--severity", type=int, default=3)
    return asyncio.run(main_async(p.parse_args()))


if __name__ == "__main__":
    sys.exit(main())
