"""Backend selection: least-loaded vs. prefix-hash routing.

Prefix-hash routing approximates prefix-cache-aware routing: requests that
share a prompt prefix (e.g. the same system prompt / RAG context) hash to
the same backend, where the KV/prefix cache is warm. The cost is load
imbalance, so an overloaded hashed backend falls back to least-loaded.
"""

from __future__ import annotations

import hashlib
from contextlib import asynccontextmanager
from dataclasses import dataclass


@dataclass
class Backend:
    name: str
    url: str  # base URL, e.g. http://vllm:8000
    model: str = ""
    in_flight: int = 0
    healthy: bool = True


class NoHealthyBackend(Exception):
    pass


class Router:
    def __init__(
        self,
        backends: list[Backend],
        strategy: str = "least_loaded",
        prefix_chars: int = 512,
        overload_factor: float = 2.0,
    ) -> None:
        if not backends:
            raise ValueError("at least one backend is required")
        if strategy not in ("least_loaded", "prefix_hash"):
            raise ValueError(f"unknown routing strategy: {strategy}")
        self.backends = backends
        self.strategy = strategy
        self.prefix_chars = prefix_chars
        self.overload_factor = overload_factor

    def _healthy(self) -> list[Backend]:
        healthy = [b for b in self.backends if b.healthy]
        if not healthy:
            raise NoHealthyBackend("no healthy backends")
        return healthy

    def _least_loaded(self, candidates: list[Backend]) -> Backend:
        return min(candidates, key=lambda b: (b.in_flight, b.name))

    def choose(self, prompt_prefix: str = "") -> Backend:
        candidates = self._healthy()
        if self.strategy == "prefix_hash" and prompt_prefix and len(candidates) > 1:
            digest = hashlib.sha256(
                prompt_prefix[: self.prefix_chars].encode("utf-8", "ignore")
            ).digest()
            hashed = candidates[int.from_bytes(digest[:8], "big") % len(candidates)]
            least = self._least_loaded(candidates)
            # Fall back if the cache-warm backend is much busier than the
            # least-loaded one: a warm cache is not worth an unbounded queue.
            if hashed.in_flight <= max(1, least.in_flight * self.overload_factor):
                return hashed
            return least
        return self._least_loaded(candidates)

    @asynccontextmanager
    async def lease(self, prompt_prefix: str = ""):
        backend = self.choose(prompt_prefix)
        backend.in_flight += 1
        try:
            yield backend
        finally:
            backend.in_flight -= 1
