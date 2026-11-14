"""Decorator pattern for diagnosis services."""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from typing import Any


class IDiagnosisService(ABC):
    @abstractmethod
    def diagnose(self, *args, **kwargs) -> Any:
        raise NotImplementedError


class BaseDiagnosisService(IDiagnosisService):
    def __init__(self, strategy=None, delegate=None):
        self.strategy = strategy
        self.delegate = delegate

    def diagnose(self, *args, **kwargs) -> Any:
        if self.strategy is not None:
            return self.strategy.diagnose(*args, **kwargs)
        if self.delegate is not None:
            return self.delegate.diagnose(*args, **kwargs)
        return {"ok": True}


class DiagnosisServiceDecorator(IDiagnosisService):
    def __init__(self, wrapped: IDiagnosisService):
        self.wrapped = wrapped

    def diagnose(self, *args, **kwargs) -> Any:
        return self.wrapped.diagnose(*args, **kwargs)


class CachingDecorator(DiagnosisServiceDecorator):
    def __init__(self, wrapped, cache=None, ttl: int = 300):
        super().__init__(wrapped)
        self.cache = cache
        self.ttl = ttl
        self._store: dict[Any, Any] = {}
        self.hits = 0
        self.misses = 0

    def _key(self, args, kwargs):
        try:
            return (args, tuple(sorted((k, repr(v)) for k, v in kwargs.items())))
        except Exception:
            return None

    def diagnose(self, *args, **kwargs):
        key = self._key(args, kwargs)
        if key is not None and key in self._store:
            self.hits += 1
            return self._store[key]
        self.misses += 1
        result = self.wrapped.diagnose(*args, **kwargs)
        if key is not None:
            self._store[key] = result
        return result

    def invalidate(self):
        self._store.clear()


class LoggingMetricsDecorator(DiagnosisServiceDecorator):
    def __init__(self, wrapped, logger=None):
        super().__init__(wrapped)
        self.logger = logger
        self.calls = 0
        self.total_time = 0.0
        self.last_duration = 0.0

    def diagnose(self, *args, **kwargs):
        start = time.perf_counter()
        result = self.wrapped.diagnose(*args, **kwargs)
        duration = time.perf_counter() - start
        self.calls += 1
        self.total_time += duration
        self.last_duration = duration
        return result


class CircuitBreakerDecorator(DiagnosisServiceDecorator):
    def __init__(self, wrapped, failure_threshold: int = 3, reset_timeout: float = 10.0):
        super().__init__(wrapped)
        self.failure_threshold = failure_threshold
        self.reset_timeout = reset_timeout
        self.failures = 0
        self.state = "CLOSED"
        self._opened_at = 0.0

    def diagnose(self, *args, **kwargs):
        if self.state == "OPEN":
            if time.time() - self._opened_at >= self.reset_timeout:
                self.state = "HALF_OPEN"
            else:
                raise RuntimeError("circuit breaker is open")
        try:
            result = self.wrapped.diagnose(*args, **kwargs)
        except Exception as exc:
            self.failures += 1
            if self.failures >= self.failure_threshold:
                self.state = "OPEN"
                self._opened_at = time.time()
            raise
        if self.state == "HALF_OPEN":
            self.state = "CLOSED"
            self.failures = 0
        return result


__all__ = [
    "IDiagnosisService",
    "BaseDiagnosisService",
    "DiagnosisServiceDecorator",
    "CachingDecorator",
    "LoggingMetricsDecorator",
    "CircuitBreakerDecorator",
]
