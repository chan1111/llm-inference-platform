"""API-key authentication and per-tenant quotas.

Tenants are configured as JSON, e.g.::

    {
      "sk-team-a": {"tenant": "team-a", "traffic_class": "interactive",
                    "requests_per_minute": 120, "token_budget": 1000000},
      "sk-team-b": {"tenant": "team-b", "traffic_class": "batch"}
    }

This is deliberately simple (static keys, in-memory counters) for a
single-node deployment; docs/ARCHITECTURE.md describes what changes at
scale (OIDC, Redis-backed counters, ...).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from .scheduler import TrafficClass


@dataclass
class Tenant:
    name: str
    traffic_class: TrafficClass = TrafficClass.INTERACTIVE
    requests_per_minute: int | None = None
    token_budget: int | None = None  # lifetime budget for the process


class QuotaExceeded(Exception):
    pass


class ApiKeyStore:
    def __init__(self, tenants_by_key: dict[str, Tenant]) -> None:
        self._by_key = tenants_by_key

    @classmethod
    def from_json(cls, raw: str) -> "ApiKeyStore":
        data = json.loads(raw)
        tenants = {}
        for key, cfg in data.items():
            tenants[key] = Tenant(
                name=cfg["tenant"],
                traffic_class=TrafficClass.parse(
                    cfg.get("traffic_class"), TrafficClass.INTERACTIVE
                ),
                requests_per_minute=cfg.get("requests_per_minute"),
                token_budget=cfg.get("token_budget"),
            )
        return cls(tenants)

    def authenticate(self, authorization: str | None) -> Tenant | None:
        if not authorization:
            return None
        token = authorization.removeprefix("Bearer ").strip()
        return self._by_key.get(token)


@dataclass
class _Usage:
    window_start: float = field(default_factory=time.monotonic)
    requests_in_window: int = 0
    tokens_used: int = 0


class QuotaManager:
    def __init__(self) -> None:
        self._usage: dict[str, _Usage] = {}

    def _usage_for(self, tenant: Tenant) -> _Usage:
        return self._usage.setdefault(tenant.name, _Usage())

    def check_request(self, tenant: Tenant) -> None:
        usage = self._usage_for(tenant)
        now = time.monotonic()
        if now - usage.window_start >= 60:
            usage.window_start = now
            usage.requests_in_window = 0
        if (
            tenant.requests_per_minute is not None
            and usage.requests_in_window >= tenant.requests_per_minute
        ):
            raise QuotaExceeded(
                f"tenant {tenant.name}: requests_per_minute exceeded"
            )
        if (
            tenant.token_budget is not None
            and usage.tokens_used >= tenant.token_budget
        ):
            raise QuotaExceeded(f"tenant {tenant.name}: token budget exhausted")
        usage.requests_in_window += 1

    def record_tokens(self, tenant: Tenant, tokens: int) -> None:
        self._usage_for(tenant).tokens_used += max(0, tokens)

    def usage_snapshot(self) -> dict[str, dict[str, int]]:
        return {
            name: {
                "requests_in_window": u.requests_in_window,
                "tokens_used": u.tokens_used,
            }
            for name, u in self._usage.items()
        }
