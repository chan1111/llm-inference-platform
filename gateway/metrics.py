"""Prometheus metrics, with a no-op fallback if the client is absent.

Each gateway app instance owns its own registry so tests can build several
apps in one process without duplicate-registration errors.
"""

from __future__ import annotations

try:
    from prometheus_client import CollectorRegistry, Counter, Gauge, Histogram
    from prometheus_client.exposition import generate_latest

    _HAVE_PROMETHEUS = True
except ImportError:  # pragma: no cover
    _HAVE_PROMETHEUS = False


class _Noop:
    def labels(self, **_kwargs):
        return self

    def inc(self, *_args):
        pass

    def observe(self, *_args):
        pass

    def set(self, *_args):
        pass


class Metrics:
    def __init__(self) -> None:
        if _HAVE_PROMETHEUS:
            self.registry = CollectorRegistry()
            self.requests = Counter(
                "gateway_requests_total",
                "Requests by tenant, traffic class and status",
                ["tenant", "traffic_class", "status"],
                registry=self.registry,
            )
            self.queue_wait = Histogram(
                "gateway_queue_wait_seconds",
                "Time spent waiting for an admission slot",
                ["traffic_class"],
                buckets=(0.001, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
                registry=self.registry,
            )
            self.ttft = Histogram(
                "gateway_ttft_seconds",
                "Time to first token (streaming) or full response (non-streaming)",
                ["traffic_class", "backend"],
                buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
                registry=self.registry,
            )
            self.tokens = Counter(
                "gateway_tokens_total",
                "Tokens served by tenant",
                ["tenant"],
                registry=self.registry,
            )
            self.in_flight = Gauge(
                "gateway_in_flight",
                "Requests currently holding an admission slot",
                registry=self.registry,
            )
            self.queue_depth = Gauge(
                "gateway_queue_depth",
                "Requests waiting for an admission slot",
                registry=self.registry,
            )
        else:  # pragma: no cover
            self.registry = None
            self.requests = _Noop()
            self.queue_wait = _Noop()
            self.ttft = _Noop()
            self.tokens = _Noop()
            self.in_flight = _Noop()
            self.queue_depth = _Noop()

    def exposition(self) -> bytes:
        if _HAVE_PROMETHEUS:
            return generate_latest(self.registry)
        return b"# prometheus_client not installed\n"  # pragma: no cover
