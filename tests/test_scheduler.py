import asyncio

import pytest

from gateway.scheduler import (
    PriorityScheduler,
    QueueFull,
    QueueTimeout,
    TrafficClass,
)

I = TrafficClass.INTERACTIVE
B = TrafficClass.BATCH


def test_batch_cannot_use_reserved_slots():
    async def run():
        sched = PriorityScheduler(capacity=2, reserved_for_interactive=1)
        await sched.acquire(B)  # batch limit = 2 - 1 = 1
        with pytest.raises(QueueTimeout):
            await sched.acquire(B, timeout=0.05)
        # Interactive can still take the reserved slot immediately.
        await sched.acquire(I, timeout=0.05)
        assert sched.in_flight == 2

    asyncio.run(run())


def test_interactive_jumps_ahead_of_waiting_batch():
    async def run():
        sched = PriorityScheduler(capacity=2, reserved_for_interactive=1)
        await sched.acquire(B)
        await sched.acquire(I)
        order = []

        async def waiter(cls, name):
            await sched.acquire(cls)
            order.append(name)
            await sched.release(cls)

        batch_waiter = asyncio.create_task(waiter(B, "batch"))
        await asyncio.sleep(0.02)
        interactive_waiter = asyncio.create_task(waiter(I, "interactive"))
        await asyncio.sleep(0.02)
        await sched.release(B)  # frees one slot: interactive must win
        await asyncio.wait_for(interactive_waiter, timeout=2)
        assert order == ["interactive"]
        await sched.release(I)  # now the batch waiter can proceed
        await asyncio.wait_for(batch_waiter, timeout=2)
        assert order == ["interactive", "batch"]

    asyncio.run(run())


def test_batch_can_borrow_reserved_when_enabled():
    async def run():
        sched = PriorityScheduler(
            capacity=2, reserved_for_interactive=1, batch_can_borrow_reserved=True
        )
        await sched.acquire(B)
        await sched.acquire(B)  # borrows the reserved slot
        assert sched.in_flight == 2
        with pytest.raises(QueueTimeout):
            await sched.acquire(I, timeout=0.05)  # non-preemptive: must wait

    asyncio.run(run())


def test_queue_full_backpressure():
    async def run():
        sched = PriorityScheduler(capacity=1, reserved_for_interactive=0, max_queue=1)
        await sched.acquire(I)
        waiter = asyncio.create_task(sched.acquire(I))
        await asyncio.sleep(0.02)
        with pytest.raises(QueueFull):
            await sched.acquire(I, timeout=0.05)
        await sched.release(I)
        await asyncio.wait_for(waiter, timeout=1)

    asyncio.run(run())


def test_slot_context_manager_releases_on_error():
    async def run():
        sched = PriorityScheduler(capacity=1, reserved_for_interactive=0)
        with pytest.raises(RuntimeError):
            async with sched.slot(I):
                raise RuntimeError("boom")
        assert sched.in_flight == 0
        await sched.acquire(I, timeout=0.05)

    asyncio.run(run())
