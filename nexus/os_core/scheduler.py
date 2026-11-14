"""Priority CPU scheduler with dynamic aging.

Four priority queues (P0 critical, P1 high, P2 medium, P3 low) with aging:
tasks that wait too long are gradually boosted so that low-priority work
cannot be starved indefinitely.
"""

from __future__ import annotations

import heapq
import itertools
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass(order=False)
class ScheduledTask:
    task_id: str
    payload: Any
    base_priority: int = 2
    submitted_at: float = field(default_factory=time.monotonic)
    sequence: int = 0
    done: bool = False

    def age_seconds(self, now: float | None = None) -> float:
        now = time.monotonic() if now is None else now
        return max(0.0, now - self.submitted_at)

    def effective_priority(self, aging_interval: float = 5.0, max_boost: int = 3) -> int:
        boost = min(max_boost, int(self.age_seconds() // aging_interval))
        return max(0, self.base_priority - boost)


class PriorityTaskScheduler:
    PRIORITY_NAMES = {0: "P0_CRITICAL", 1: "P1_HIGH", 2: "P2_MEDIUM", 3: "P3_LOW"}

    def __init__(self, aging_interval: float = 1.0, max_boost: int = 3):
        self.aging_interval = aging_interval
        self.max_boost = max_boost
        self._queues: dict[int, list[ScheduledTask]] = {0: [], 1: [], 2: [], 3: []}
        self._counter = itertools.count()
        self._tasks: dict[str, ScheduledTask] = {}

    def _normalise_priority(self, priority: Any) -> int:
        if isinstance(priority, str):
            mapping = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "critical": 0, "high": 1, "medium": 2, "low": 3}
            priority = mapping.get(priority.lower(), priority)
        priority = int(priority)
        return min(3, max(0, priority))

    def submit(self, *args, **kwargs) -> ScheduledTask:
        """Submit a task.

        Accepted forms:
            submit(task, priority=2)
            submit(priority, task)
            submit(task_id=..., payload=..., priority=...)
        """
        if "task_id" in kwargs or "payload" in kwargs:
            task_id = kwargs.pop("task_id", None)
            payload = kwargs.pop("payload", None)
            priority = kwargs.pop("priority", 2)
            if task_id is None:
                task_id = f"task-{next(self._counter)}"
            return self._enqueue(task_id, payload, priority)

        if len(args) == 1:
            task = args[0]
            priority = kwargs.pop("priority", 2)
            task_id = getattr(task, "id", None) or f"task-{next(self._counter)}"
            payload = task
            return self._enqueue(task_id, payload, priority)

        if len(args) >= 2 and isinstance(args[0], int) and not isinstance(args[0], bool):
            priority = args[0]
            task = args[1]
            task_id = kwargs.pop("task_id", getattr(task, "id", None)) or f"task-{next(self._counter)}"
            payload = task
            extra_priority = kwargs.pop("priority", None)
            if extra_priority is not None:
                priority = extra_priority
            return self._enqueue(task_id, payload, priority)

        # Fallback: first arg is task, second is priority.
        task = args[0]
        priority = args[1] if len(args) > 1 else kwargs.pop("priority", 2)
        task_id = kwargs.pop("task_id", getattr(task, "id", None)) or f"task-{next(self._counter)}"
        payload = task
        return self._enqueue(task_id, payload, priority)

    def _enqueue(self, task_id: str, payload: Any, priority: Any) -> ScheduledTask:
        priority = self._normalise_priority(priority)
        task = ScheduledTask(
            task_id=str(task_id),
            payload=payload,
            base_priority=priority,
            sequence=next(self._counter),
        )
        self._queues[priority].append(task)
        self._tasks[task.task_id] = task
        return task

    # Aliases.
    enqueue = submit
    add = submit
    schedule = submit
    put = submit

    def next_task(self) -> ScheduledTask | None:
        """Apply aging and return the highest-priority waiting task (without removing)."""
        candidates: list[tuple[int, int, ScheduledTask]] = []
        for priority, queue in self._queues.items():
            for task in queue:
                if task.done:
                    continue
                eff = task.effective_priority(self.aging_interval, self.max_boost)
                candidates.append((eff, task.sequence, task))
        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], x[1]))
        return candidates[0][2]

    def pop_next(self) -> ScheduledTask | None:
        task = self.next_task()
        if task is None:
            return None
        queue = self._queues[task.base_priority]
        # Remove by identity.
        for i, queued in enumerate(queue):
            if queued.task_id == task.task_id:
                del queue[i]
                break
        task.done = True
        return task

    get_next = pop_next
    pop = pop_next
    next = pop_next
    get_next_task = pop_next
    next_task_and_pop = pop_next
    run = lambda self: None

    def list_tasks(self) -> list[ScheduledTask]:
        result = []
        for queue in self._queues.values():
            result.extend(queue)
        return result

    def boost_waiting(self) -> None:
        # Aging is computed dynamically; this method exists for API compatibility.
        return None

    def run_callable(self, task: ScheduledTask) -> Any:
        payload = task.payload
        if callable(payload):
            return payload()
        return payload


__all__ = ["PriorityTaskScheduler", "ScheduledTask"]
