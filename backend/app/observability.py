"""Dependency-free Prometheus metrics for the API process.

The exposition is intentionally small: request counters plus duration sums and
counts. It is enough to alert on error rate and latency without shipping a
metrics backend or adding a client dependency. Scrape ``/metrics`` with your
own Prometheus (or compatible) server.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict

_STARTED_AT = time.time()
_lock = threading.Lock()
_requests: dict[tuple[str, str, int], int] = defaultdict(int)
_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
_duration_count: dict[tuple[str, str], int] = defaultdict(int)


def record_request(
    *, method: str, route: str, status_code: int, duration_seconds: float
) -> None:
    """Record one completed request. ``route`` must be a low-cardinality path."""
    key = (method.upper(), route, int(status_code))
    duration_key = (method.upper(), route)
    with _lock:
        _requests[key] += 1
        _duration_sum[duration_key] += max(0.0, duration_seconds)
        _duration_count[duration_key] += 1


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render_metrics(*, environment: str, version: str) -> str:
    with _lock:
        requests = dict(_requests)
        duration_sum = dict(_duration_sum)
        duration_count = dict(_duration_count)

    lines = [
        "# HELP oneone_app_info Build information for this API process.",
        "# TYPE oneone_app_info gauge",
        (
            f'oneone_app_info{{environment="{_escape(environment)}",'
            f'version="{_escape(version)}"}} 1'
        ),
        "# HELP oneone_process_start_time_seconds Unix time when the process started.",
        "# TYPE oneone_process_start_time_seconds gauge",
        f"oneone_process_start_time_seconds {_STARTED_AT:.3f}",
        "# HELP oneone_http_requests_total HTTP requests handled, by method, route, and status.",
        "# TYPE oneone_http_requests_total counter",
    ]
    for (method, route, status_code), count in sorted(requests.items()):
        lines.append(
            f'oneone_http_requests_total{{method="{_escape(method)}",'
            f'route="{_escape(route)}",status="{status_code}"}} {count}'
        )

    lines.extend(
        [
            "# HELP oneone_http_request_duration_seconds HTTP request latency.",
            "# TYPE oneone_http_request_duration_seconds summary",
        ]
    )
    for key in sorted(duration_sum):
        method, route = key
        labels = f'method="{_escape(method)}",route="{_escape(route)}"'
        lines.append(
            f"oneone_http_request_duration_seconds_sum{{{labels}}} "
            f"{duration_sum[key]:.6f}"
        )
        lines.append(
            f"oneone_http_request_duration_seconds_count{{{labels}}} "
            f"{duration_count[key]}"
        )
    return "\n".join(lines) + "\n"
