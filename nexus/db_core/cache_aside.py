"""Cache-Aside (lazy loading) pattern with Redis or an in-memory fallback."""

from __future__ import annotations

import json
import threading
import time
from typing import Any, Callable


class _InMemoryCache:
    def __init__(self):
        self._data: dict[str, tuple[Any, float | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> Any:
        with self._lock:
            item = self._data.get(key)
            if item is None:
                return None
            value, expires_at = item
            if expires_at is not None and time.time() > expires_at:
                del self._data[key]
                return None
            return value

    def set(self, key: str, value: Any, ex: int | None = None) -> None:
        with self._lock:
            expires_at = (time.time() + ex) if ex else None
            self._data[key] = (value, expires_at)

    def setex(self, key: str, time_seconds: int, value: Any) -> None:
        self.set(key, value, ex=time_seconds)

    def delete(self, key: str) -> None:
        with self._lock:
            self._data.pop(key, None)

    def exists(self, key: str) -> bool:
        return self.get(key) is not None


class CacheAside:
    def __init__(self, client: Any = None, ttl: int = 300, key_prefix: str = ""):
        self.client = client if client is not None else _InMemoryCache()
        self.ttl = ttl
        self.key_prefix = key_prefix
        self.hits = 0
        self.misses = 0

    def _key(self, key: str) -> str:
        return f"{self.key_prefix}{key}" if self.key_prefix else key

    def _serialize(self, value: Any) -> Any:
        # Redis clients need strings; in-memory can keep objects.
        if isinstance(self.client, _InMemoryCache):
            return value
        try:
            return json.dumps(value, default=str)
        except Exception:
            return value

    def _deserialize(self, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(self.client, _InMemoryCache):
            return value
        if isinstance(value, (bytes, bytearray)):
            value = value.decode("utf-8", errors="replace")
        if isinstance(value, str):
            try:
                return json.loads(value)
            except Exception:
                return value
        return value

    def get(self, key: str, loader: Callable[[], Any] | None = None) -> Any:
        key = self._key(key)
        raw = self._client_get(key)
        if raw is not None:
            self.hits += 1
            return self._deserialize(raw)
        self.misses += 1
        if loader is not None:
            value = loader()
            self.put(key, value)
            return value
        return None

    def _client_get(self, key: str) -> Any:
        if hasattr(self.client, "get"):
            return self.client.get(key)
        return None

    def put(self, key: str, value: Any, ttl: int | None = None) -> None:
        key = self._key(key)
        ttl = self.ttl if ttl is None else ttl
        payload = self._serialize(value)
        if hasattr(self.client, "setex"):
            try:
                self.client.setex(key, ttl, payload)
                return
            except Exception:
                pass
        if hasattr(self.client, "set"):
            try:
                # redis-py supports ex=...
                self.client.set(key, payload, ex=ttl)
                return
            except TypeError:
                self.client.set(key, payload)
                return
            except Exception:
                pass
        # Fallback.
        if hasattr(self.client, "set"):
            self.client.set(key, payload)

    set = put

    def invalidate(self, key: str) -> None:
        self.delete(key)

    def delete(self, key: str) -> None:
        key = self._key(key)
        if hasattr(self.client, "delete"):
            try:
                self.client.delete(key)
            except Exception:
                pass
        if hasattr(self.client, "pop"):
            self.client.pop(key, None)

    def get_or_load(self, key: str, loader: Callable[[], Any]) -> Any:
        return self.get(key, loader=loader)

    def stats(self) -> dict[str, int]:
        return {"hits": self.hits, "misses": self.misses, "ttl": self.ttl}


# Aliases.
CacheAsidePattern = CacheAside
CacheAsideCache = CacheAside
RedisCacheAside = CacheAside


__all__ = ["CacheAside", "CacheAsidePattern", "CacheAsideCache", "RedisCacheAside", "_InMemoryCache"]
