"""A managed worker thread pool."""

from __future__ import annotations

import queue
import threading
import uuid
from concurrent.futures import Future
from typing import Any, Callable


class WorkerThreadPool:
    def __init__(self, num_workers: int = 4, name: str = "nexus-worker"):
        if num_workers < 1:
            raise ValueError("num_workers must be positive")
        self.num_workers = num_workers
        self.name = name
        self._task_queue: queue.Queue = queue.Queue()
        self._workers: list[threading.Thread] = []
        self._stopped = False
        self._lock = threading.Lock()
        self._active = 0
        self._start_workers()

    def _start_workers(self) -> None:
        for i in range(self.num_workers):
            thread = threading.Thread(target=self._worker_loop, name=f"{self.name}-{i}", daemon=True)
            thread.start()
            self._workers.append(thread)

    def _worker_loop(self) -> None:
        while True:
            item = self._task_queue.get()
            if item is None:
                self._task_queue.task_done()
                break
            fn, args, kwargs, future = item
            with self._lock:
                self._active += 1
            try:
                result = fn(*args, **kwargs)
                future.set_result(result)
            except Exception as exc:  # pragma: no cover - exercised by callers
                future.set_exception(exc)
            finally:
                with self._lock:
                    self._active -= 1
                self._task_queue.task_done()

    def submit(self, fn: Callable, *args, **kwargs) -> Future:
        if self._stopped:
            raise RuntimeError("thread pool is shut down")
        future = Future()
        self._task_queue.put((fn, args, kwargs, future))
        return future

    def map(self, fn: Callable, iterable):
        futures = [self.submit(fn, item) for item in iterable]
        return [f.result() for f in futures]

    @property
    def active_workers(self) -> int:
        with self._lock:
            return self._active

    def shutdown(self, wait: bool = True) -> None:
        if self._stopped:
            return
        self._stopped = True
        for _ in self._workers:
            self._task_queue.put(None)
        if wait:
            for thread in self._workers:
                thread.join(timeout=5)
        self._workers.clear()

    # Alias used by some callers.
    close = shutdown
    stop = shutdown


ThreadPool = WorkerThreadPool
ManagedThreadPool = WorkerThreadPool


__all__ = ["WorkerThreadPool", "ThreadPool", "ManagedThreadPool"]
