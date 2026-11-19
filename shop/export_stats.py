"""Opt-in counter for spans exported to LaunchDarkly by the observability plugin.

Wraps the plugin's trace exporter so the shop log states how many spans left the process and
whether the export succeeded. Debug aid only; enabled with SHOP_EXPORT_STATS=true.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter
from typing import Any

log = logging.getLogger("shop.export")

_counts: Counter[str] = Counter()
_lock = threading.Lock()
_sample: dict[str, Any] = {}


def install(interval_seconds: float = 30.0) -> bool:
    try:
        from ldobserve._otel.sampling_trace_exporter import SamplingTraceExporter
    except ImportError:
        log.warning("export stats unavailable: plugin exporter not found")
        return False

    original = SamplingTraceExporter.export

    def export(self: Any, spans: Any) -> Any:
        result = original(self, spans)
        with _lock:
            _counts[f"spans_{getattr(result, 'name', result)}"] += len(spans)
            _counts["batches"] += 1
            for span in spans:
                attrs = dict(span.attributes or {})
                if "feature_flag.key" in attrs:
                    _counts["spans_with_feature_flag_key"] += 1
                    _sample["flag_span"] = {"name": span.name, "attributes": attrs}
                if "nr.entryPoint" in attrs:
                    _sample["entry_span"] = {
                        "name": span.name,
                        "attributes": attrs,
                        "events": [e.name for e in span.events],
                        "status": str(span.status.status_code),
                        "kind": str(span.kind),
                    }
        return result

    SamplingTraceExporter.export = export

    def report() -> None:
        first = True
        while True:
            time.sleep(interval_seconds)
            with _lock:
                snapshot = dict(_counts)
                _counts.clear()
                sample = dict(_sample) if first else {}
            fields: dict[str, Any] = {"window_s": interval_seconds, **snapshot}
            if sample:
                fields["sample"] = sample
                first = False
            log.info("launchdarkly span export", extra={"extra_fields": fields})

    threading.Thread(target=report, name="export-stats", daemon=True).start()
    return True
