"""Run stage against a scripted, fake LaunchDarkly for working on the console and wall pages.

No real service is touched. The PIN is 1111. Every round reports a rollback after a few polls.

  .venv/bin/python scripts/console_demo.py   # then open http://127.0.0.1:8010/console
"""

from __future__ import annotations

import os
import sys

import uvicorn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from stage.app import create_app  # noqa: E402
from stage.config import Settings  # noqa: E402
from stage.store import MemoryStore  # noqa: E402
from tests.test_stage_rounds import FakeLD, release  # noqa: E402


class LoopingFakeLD(FakeLD):
    """Each release is in progress for a few polls, then LaunchDarkly 'rolls it back'."""

    def start_release(self, flag_key: str, body: dict) -> dict:
        self.script = [release("in_progress", started=1000)] * 6 + [
            release(
                "reverted",
                "reverted_regression_detected",
                started=1000,
                ended=22400,
                metrics={
                    "otel.http.5XX": "ok",
                    "otel.http.error": "regressed",
                    "otel.http.latency": "ok",
                },
            )
        ]
        return super().start_release(flag_key, body)


async def fake_shop(user_key: str) -> tuple[int, dict]:
    return 200, {"variation": "v1", "status": 200, "duration_ms": 22.0}


def main() -> None:
    settings = Settings(
        console_pin="1111",
        poll_seconds=1.0,
        result_hold_seconds=6,
        cooldown_seconds=2,
        arm_countdown_seconds=5,
        public_base_url="http://127.0.0.1:8010",
    )
    app = create_app(settings, ld=LoopingFakeLD([]), store=MemoryStore(), shop_order=fake_shop)
    uvicorn.run(app, host="127.0.0.1", port=8010, log_level="warning")


if __name__ == "__main__":
    main()
