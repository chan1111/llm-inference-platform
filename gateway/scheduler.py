"""Priority-aware admission control for a single inference node.

The core idea: total concurrency is capped at ``capacity`` (roughly, how many
requests the GPU can batch usefully), and ``reserved`` slots are kept for
interactive traffic. Batch traffic may only use ``capacity - reserved``
slots, so a batch flood can never fully starve interactive requests.

Trade-off: reserved slots sit idle when no interactive traffic arrives.
``batch_can_borrow_reserved=True`` lets batch borrow them while no
interactive request is waiting, at the cost of an interactive request that
arrives mid-flight having to wait for a batch request to finish (admission
is non-preemptive). The headline experiment in this repo measures both
policies; see docs/ARCHITECTURE.md.
"""

from __future__ import annotations

import asyncio
import enum
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field


class TrafficClass(enum.Enum):
    INTERACTIVE = "interactive"
    BATCH = "batch"

    @classmethod
    def parse(cls, value: str | None, default: "TrafficClass") -> "TrafficClass":
        if value is None:
            return default
        try:
            return cls(value.strip().lower())
        except ValueError:
            return default


class QueueFull(Exception):
    """Raised when the waiting queue is at its limit (backpressure)."""


class QueueTimeout(Exception):
    """Raised when a request waits longer than its queue timeout."""


@dataclass
class SchedulerStats:
    admitted: dict[str, int] = field(default_factory=dict)
    rejected: dict[str, int] = field(default_factory=dict)
    total_wait_seconds: dict[str, float] = field(default_factory=dict)


class PriorityScheduler:
    def __init__(
        self,
        capacity: int,
        reserved_for_interactive: int = 1,
        max_queue: int = 128,
        batch_can_borrow_reserved: bool = False,
    ) -> None:
        if capacity < 1:
            raise ValueError("capacity must be >= 1")
        if not 0 <= reserved_for_interactive < capacity:
            raise ValueError("reserved_for_interactive must be in [0, capacity)")
        self.capacity = capacity
        self.reserved = reserved_for_interactive
        self.max_queue = max_queue
        self.batch_can_borrow = batch_can_borrow_reserved
        self._in_flight = 0
        self._waiting: dict[TrafficClass, int] = {c: 0 for c in TrafficClass}
        self._cond = asyncio.Condition()
        self.stats = SchedulerStats()

    @property
    def in_flight(self) -> int:
        return self._in_flight

    @property
    def queue_depth(self) -> int:
        return sum(self._waiting.values())

    def _can_admit(self, cls: TrafficClass) -> bool:
        if cls is TrafficClass.INTERACTIVE:
            return self._in_flight < self.capacity
        # Batch: never jump ahead of a waiting interactive request.
        if self._waiting[TrafficClass.INTERACTIVE] > 0:
            return False
        limit = self.capacity if self.batch_can_borrow else self.capacity - self.reserved
        return self._in_flight < limit

    async def acquire(
        self, cls: TrafficClass, timeout: float | None = None
    ) -> float:
        """Wait for a slot. Returns queue wait time in seconds."""
        start = time.monotonic()
        async with self._cond:
            if not self._can_admit(cls) and self.queue_depth >= self.max_queue:
                self.stats.rejected[cls.value] = (
                    self.stats.rejected.get(cls.value, 0) + 1
                )
                raise QueueFull(f"queue full ({self.max_queue})")
            self._waiting[cls] += 1
            try:
                deadline = None if timeout is None else start + timeout
                while not self._can_admit(cls):
                    wait = None
                    if deadline is not None:
                        wait = deadline - time.monotonic()
                        if wait <= 0:
                            self.stats.rejected[cls.value] = (
                                self.stats.rejected.get(cls.value, 0) + 1
                            )
                            raise QueueTimeout(
                                f"waited > {timeout}s for a {cls.value} slot"
                            )
                    try:
                        await asyncio.wait_for(self._cond.wait(), timeout=wait)
                    except asyncio.TimeoutError:
                        continue  # re-check deadline / admission
                self._in_flight += 1
            finally:
                self._waiting[cls] -= 1
                # Wake others: admission state changed either way.
                self._cond.notify_all()
        waited = time.monotonic() - start
        self.stats.admitted[cls.value] = self.stats.admitted.get(cls.value, 0) + 1
        self.stats.total_wait_seconds[cls.value] = (
            self.stats.total_wait_seconds.get(cls.value, 0.0) + waited
        )
        return waited

    async def release(self, cls: TrafficClass) -> None:
        async with self._cond:
            if self._in_flight <= 0:
                raise RuntimeError("release() without a held slot")
            self._in_flight -= 1
            self._cond.notify_all()

    @asynccontextmanager
    async def slot(self, cls: TrafficClass, timeout: float | None = None):
        waited = await self.acquire(cls, timeout=timeout)
        try:
            yield waited
        finally:
            await self.release(cls)
