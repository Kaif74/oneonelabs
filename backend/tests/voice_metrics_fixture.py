"""Shared telemetry test fixture for the voice metric registry (PR 2).

Builds an ``InMemorySpanExporter`` plus an ``InMemoryMetricReader`` and installs
them through the PR 1 telemetry seam, then resets the PR 2 instrument cache so
each test observes only the instruments it creates. The reader walkers are
deliberately read-only helpers: they never mutate or flush a provider.
"""

from __future__ import annotations

from app import telemetry, voice_metrics
from app.core.config import Settings

try:  # pragma: no cover - SDK is a test dependency
    from opentelemetry.sdk.metrics.export import InMemoryMetricReader
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
except ImportError as exc:  # pragma: no cover
    raise RuntimeError("opentelemetry-sdk is required for the voice metric fixture") from exc


def enable_voice_telemetry(**settings_overrides):
    """Install in-memory span/metric exporters and return ``(exporter, reader)``."""
    exporter = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    telemetry.reset_telemetry_for_tests()
    telemetry.configure_telemetry(
        service_name="oneone-api",
        environment="test",
        version="1",
        instance_id="test",
        settings=Settings(_env_file=None, **settings_overrides),
        span_exporter=exporter,
        metric_reader=reader,
    )
    voice_metrics.reset_voice_metrics_for_tests()
    return exporter, reader


def _data_points(reader, name: str):
    data = reader.get_metrics_data()
    if data is None:
        return []
    points = []
    for resource_metrics in data.resource_metrics:
        for scope_metrics in resource_metrics.scope_metrics:
            for metric in scope_metrics.metrics:
                if metric.name == name:
                    points.extend(metric.data.data_points)
    return points


def _point_matches(point, labels: dict[str, str]) -> bool:
    attributes = dict(point.attributes or {})
    return all(attributes.get(key) == value for key, value in labels.items())


def histogram_count(reader, name: str, **labels: str) -> int:
    """Return the total count recorded for histogram ``name``."""
    total = 0
    for point in _data_points(reader, name):
        if _point_matches(point, labels):
            total += int(point.count)
    return total


def histogram_sum(reader, name: str, **labels: str) -> float:
    """Return the summed value recorded for histogram ``name``."""
    total = 0.0
    for point in _data_points(reader, name):
        if _point_matches(point, labels):
            total += float(point.sum)
    return total


def gauge_value(reader, name: str, **labels: str) -> float:
    """Return the absolute gauge value for ``name`` matching ``labels``."""
    total = 0.0
    for point in _data_points(reader, name):
        if _point_matches(point, labels):
            total += float(point.value)
    return total


def counter_value(reader, name: str, **labels: str) -> int:
    """Return the total counter value for ``name`` matching ``labels``."""
    total = 0
    for point in _data_points(reader, name):
        if _point_matches(point, labels):
            total += int(point.value)
    return total
