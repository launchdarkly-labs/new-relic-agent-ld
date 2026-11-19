"""Offline proof of how the New Relic agent's LaunchDarkly hook behaves. No credentials needed.

Answers spike questions 5 and 6 at the code level:
  5. multi-context: what does the hook write to feature_flag.context.id?
  6. does a second evaluation in the same transaction overwrite the first flag's attributes?
Also shows that an evaluation outside a transaction adds nothing.
"""

from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("NEW_RELIC_LAUNCH_DARKLY_ENABLED", "true")
os.environ.setdefault("NEW_RELIC_OPENTELEMETRY_ENABLED", "true")
os.environ.setdefault("NEW_RELIC_MONITOR_MODE", "false")
os.environ.setdefault("NEW_RELIC_DEVELOPER_MODE", "true")  # instrument without a collector
os.environ.setdefault("NEW_RELIC_LOG", "stderr")
os.environ.setdefault("NEW_RELIC_LOG_LEVEL", "error")
os.environ.setdefault("NEW_RELIC_APP_NAME", "spike-local")

import newrelic.agent  # noqa: E402

newrelic.agent.initialize()

import ldclient  # noqa: E402
from ldclient import Context  # noqa: E402
from ldclient.config import Config  # noqa: E402
from ldclient.integrations.test_data import TestData  # noqa: E402


def feature_attrs(trace: object) -> dict:
    attrs = getattr(trace, "user_attributes", {})
    return {k: v for k, v in attrs.items() if k.startswith("feature_flag.")}


def main() -> int:
    td = TestData.data_source()
    td.update(td.flag("checkout-engine").variations("v1", "v2").variation_for_all(1))
    td.update(td.flag("other-flag").variations(False, True).variation_for_all(1))
    config = Config("sdk-offline-spike", update_processor_class=td, send_events=False)
    hooks = [h.metadata.name for h in config.hooks]
    print(json.dumps({"hooks_on_config": hooks}))
    if "newrelic-hook" not in hooks:
        print("FAIL: agent hook not added; is NEW_RELIC_LAUNCH_DARKLY_ENABLED=true?")
        return 1
    ldclient.set_config(config)
    client = ldclient.get()

    app = newrelic.agent.register_application(timeout=1.0)
    user = Context.builder("user-1").kind("user").build()
    multi = Context.create_multi(user, Context.builder("req-1").kind("request").build())

    results: dict[str, object] = {}

    # Outside any transaction: nothing recorded.
    client.variation("checkout-engine", user, "v1")
    results["outside_transaction_trace"] = newrelic.agent.current_trace() is None

    with newrelic.agent.BackgroundTask(app, "single-user-context"):
        client.variation("checkout-engine", user, "v1")
        results["single_user_context"] = feature_attrs(newrelic.agent.current_trace())

    with newrelic.agent.BackgroundTask(app, "multi-context"):
        client.variation("checkout-engine", multi, "v1")
        results["multi_context"] = feature_attrs(newrelic.agent.current_trace())

    with newrelic.agent.BackgroundTask(app, "two-flags"):
        client.variation("checkout-engine", user, "v1")
        first = dict(feature_attrs(newrelic.agent.current_trace()))
        client.variation("other-flag", user, False)
        second = feature_attrs(newrelic.agent.current_trace())
        results["two_flags"] = {
            "after_first": first,
            "after_second": second,
            "first_flag_key_survives": second.get("feature_flag.key") == "checkout-engine",
        }

    print(json.dumps(results, indent=2, default=str))
    multi_id = results["multi_context"].get("feature_flag.context.id")  # type: ignore[union-attr]
    print()
    print("Q5 multi-context feature_flag.context.id =", repr(multi_id))
    print(
        "Q6 second evaluation overwrote the first flag:",
        not results["two_flags"]["first_flag_key_survives"],
    )  # type: ignore[index]
    return 0


if __name__ == "__main__":
    sys.exit(main())
