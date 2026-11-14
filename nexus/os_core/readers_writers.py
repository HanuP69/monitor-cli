"""Readers-Writers synchronisation primitive.

A read/write lock with shared (S) locks for readers and exclusive (X) locks
for writers.  Writers are given priority over new readers so that a steady
stream of readers cannot starve a waiting writer.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any


class ReadWriteLock:
    def __init__(self):
        self._condition = threading.Condition()
        self._readers = 0
        self._writer = False
        self._writers_waiting = 0

    # ------------------------------------------------------------------ reads
    def acquire_read(self) -> "_ReadContext":
        with self._condition:
            while self._writer or self._writers_waiting > 0:
                self._condition.wait()
            self._readers += 1
        return _ReadContext(self)

    def release_read(self) -> None:
        with self._condition:
            self._readers = max(0, self._readers - 1)
            if self._readers == 0:
                self._condition.notify_all()

    # ----------------------------------------------------------------- writes
    def acquire_write(self) -> "_WriteContext":
        with self._condition:
            self._writers_waiting += 1
            while self._readers > 0 or self._writer:
                self._condition.wait()
            self._writers_waiting = max(0, self._writers_waiting - 1)
            self._writer = True
        return _WriteContext(self)

    def release_write(self) -> None:
        with self._condition:
            self._writer = False
            self._condition.notify_all()

    # ----------------------------------------------------------------- helpers
    @contextmanager
    def read(self):
        self.acquire_read()
        try:
            yield self
        finally:
            self.release_read()

    @contextmanager
    def write(self):
        self.acquire_write()
        try:
            yield self
        finally:
            self.release_write()

    def read_lock(self):
        return self.read()

    def write_lock(self):
        return self.write()

    @property
    def readers(self) -> int:
        return self._readers

    @property
    def writer_active(self) -> bool:
        return self._writer


class _ReadContext:
    def __init__(self, lock: ReadWriteLock):
        self.lock = lock

    def __enter__(self):
        return self.lock

    def __exit__(self, *exc):
        self.lock.release_read()
        return False

    def release(self) -> None:
        self.lock.release_read()


class _WriteContext:
    def __init__(self, lock: ReadWriteLock):
        self.lock = lock

    def __enter__(self):
        return self.lock

    def __exit__(self, *exc):
        self.lock.release_write()
        return False

    def release(self) -> None:
        self.lock.release_write()


# Aliases.
ReadersWritersLock = ReadWriteLock
RWLock = ReadWriteLock
SharedExclusiveLock = ReadWriteLock


__all__ = ["ReadWriteLock", "ReadersWritersLock", "RWLock", "SharedExclusiveLock"]
