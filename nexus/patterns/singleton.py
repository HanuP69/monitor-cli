"""Thread-safe Singleton with double-checked locking."""

from __future__ import annotations

import threading
from typing import Any


class DatabaseConnectionPoolSingleton:
    _instance = None
    _lock = threading.RLock()
    _initialized = False

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, dsn: str | None = None, min_size: int = 1, max_size: int = 10):
        if self._initialized:
            return
        self.dsn = dsn
        self.min_size = min_size
        self.max_size = max_size
        self.created = True
        self._initialized = True

    @classmethod
    def get_instance(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(*args, **kwargs)
        # If already created, ignore new args (standard singleton behaviour).
        if not cls._instance._initialized:
            cls._instance.__init__(*args, **kwargs)
        return cls._instance

    @classmethod
    def instance(cls, *args, **kwargs):
        return cls.get_instance(*args, **kwargs)

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None
            # Resetting the flag requires a fresh instance; handle lazily.
            cls._initialized = False


class RedisClientSingleton:
    _instance = None
    _lock = threading.RLock()
    _initialized = False

    def __new__(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, url: str | None = None):
        if self._initialized:
            return
        self.url = url
        self.created = True
        self._initialized = True

    @classmethod
    def get_instance(cls, *args, **kwargs):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(*args, **kwargs)
        return cls._instance

    @classmethod
    def instance(cls, *args, **kwargs):
        return cls.get_instance(*args, **kwargs)

    @classmethod
    def reset(cls) -> None:
        with cls._lock:
            cls._instance = None
            cls._initialized = False


def singleton(cls):
    instances = {}
    lock = threading.Lock()

    def get(*args, **kwargs):
        if cls not in instances:
            with lock:
                if cls not in instances:
                    instances[cls] = cls(*args, **kwargs)
        return instances[cls]

    get.reset = lambda: instances.pop(cls, None)
    return get


__all__ = [
    "DatabaseConnectionPoolSingleton",
    "RedisClientSingleton",
    "singleton",
]
