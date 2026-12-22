import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

QUEUE_TIMEOUT_SECONDS = 120.0
TASK_TTL_SECONDS = 600.0


@dataclass(frozen=True)
class SlotLimits:
    queue_timeout: float = QUEUE_TIMEOUT_SECONDS
    ttl: float = TASK_TTL_SECONDS
    clock: Callable[[], float] = time.monotonic


class TaskSlots:
    def __init__(self, max_in_flight: int, max_waiting: int, limits: SlotLimits) -> None:
        self._max_in_flight = max_in_flight
        self._max_waiting = max_waiting
        self._limits = limits
        self._active = 0
        self._reserved_unbound = 0
        self._tasks: dict[str, float] = {}
        self._waiters: list[asyncio.Event] = []

    async def acquire(self) -> bool:
        self.prune()
        if self._can_admit():
            self._reserve()
            return True
        if len(self._waiters) >= self._max_waiting:
            return False
        event = asyncio.Event()
        self._waiters.append(event)
        try:
            await asyncio.wait_for(event.wait(), self._limits.queue_timeout)
        except TimeoutError:
            self._discard(event)
            return False
        return True

    def bind(self, task_id: str) -> None:
        self._reserved_unbound -= 1
        self._tasks[task_id] = self._limits.clock()

    def release_reservation(self) -> None:
        self._reserved_unbound -= 1
        self._free_one()

    def release_task(self, task_id: str) -> None:
        if self._tasks.pop(task_id, None) is None:
            return
        self._free_one()

    def prune(self) -> None:
        now = self._limits.clock()
        for task_id, bound_at in list(self._tasks.items()):
            if now - bound_at < self._limits.ttl:
                continue
            del self._tasks[task_id]
            self._free_one()

    def _can_admit(self) -> bool:
        return self._active < self._max_in_flight and not self._waiters

    def _reserve(self) -> None:
        self._active += 1
        self._reserved_unbound += 1

    def _discard(self, event: asyncio.Event) -> None:
        if event.is_set():
            self._reserved_unbound -= 1
            self._free_one()
            return
        if event in self._waiters:
            self._waiters.remove(event)

    def _free_one(self) -> None:
        self._active -= 1
        if not self._waiters:
            return
        event = self._waiters.pop(0)
        self._active += 1
        self._reserved_unbound += 1
        event.set()
