"""Diagnostic control for spike question 2. Not part of the demo and not a fallback.

Sends OpenTelemetry-shaped HTTP server spans through the same observability plugin, with flag
evaluations recorded by LaunchDarkly's own tracing hook and no New Relic agent in the process.
If LaunchDarkly produces otel.* metric events for these spans but not for the spans the New
Relic agent forwards, the gap is in how the forwarded spans are shaped.
"""

from __future__ import annotations

import argparse
import os
import sys
import time

import ldclient
from ldclient import Context
from ldclient.config import Config
from ldobserve import ObservabilityConfig, ObservabilityPlugin, observe
from opentelemetry.trace import SpanKind


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--requests", type=int, default=3000)
    p.add_argument("--users", type=int, default=500)
    p.add_argument("--rps", type=float, default=50.0)
    args = p.parse_args()

    flag = os.environ.get("LD_FLAG_KEY", "checkout-engine")
    plugin = ObservabilityPlugin(
        ObservabilityConfig(service_name="break-the-release-control", service_version="control")
    )
    ldclient.set_config(Config(os.environ["LD_SDK_KEY"], plugins=[plugin]))
    client = ldclient.get()
    if not client.is_initialized():
        print("LaunchDarkly client failed to initialize")
        return 1
    tracer = observe._instance._tracer
    interval = 1.0 / args.rps
    for i in range(args.requests):
        user = Context.builder(f"control-{i % args.users:04d}").kind("user").build()
        with tracer.start_as_current_span(
            "POST /api/checkout",
            kind=SpanKind.SERVER,
            attributes={
                "http.request.method": "POST",
                "http.route": "/api/checkout",
                "url.path": "/api/checkout",
                "url.scheme": "http",
                "server.address": "control",
            },
        ) as span:
            client.variation(flag, user, "v1")
            time.sleep(0.005)
            span.set_attribute("http.response.status_code", 200)
        time.sleep(max(0.0, interval - 0.005))
        if i % 500 == 0:
            print("sent", i, flush=True)
    observe._instance._otel_configuration._tracer_provider.force_flush()
    client.close()
    print("done", args.requests)
    return 0


if __name__ == "__main__":
    sys.exit(main())
