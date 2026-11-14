"""O(1) LRU cache using a hash map plus a doubly linked list."""

from __future__ import annotations

import threading
from typing import Any, Generic, Optional, TypeVar

K = TypeVar("K")
V = TypeVar("V")


class _Node:
    __slots__ = ("key", "value", "prev", "next")

    def __init__(self, key: Any = None, value: Any = None):
        self.key = key
        self.value = value
        self.prev: "_Node | None" = None
        self.next: "_Node | None" = None


class LRUCache(Generic[K, V]):
    def __init__(self, capacity: int = 128):
        if capacity < 1:
            raise ValueError("capacity must be a positive integer")
        self.capacity = capacity
        self._map: dict[K, _Node] = {}
        self.head = _Node()  # most-recently-used side
        self.tail = _Node()  # least-recently-used side
        self.head.next = self.tail
        self.tail.prev = self.head
        self.hits = 0
        self.misses = 0
        self.evictions = 0
        self._lock = threading.RLock()

    def _remove(self, node: _Node) -> None:
        node.prev.next = node.next
        node.next.prev = node.prev

    def _add_front(self, node: _Node) -> None:
        node.prev = self.head
        node.next = self.head.next
        self.head.next.prev = node
        self.head.next = node

    def get(self, key: K, default: Any = None) -> V | None:
        with self._lock:
            node = self._map.get(key)
            if node is None:
                self.misses += 1
                return default
            self.hits += 1
            self._remove(node)
            self._add_front(node)
            return node.value

    def put(self, key: K, value: V) -> tuple[K, V] | None:
        with self._lock:
            node = self._map.get(key)
            if node is not None:
                node.value = value
                self._remove(node)
                self._add_front(node)
                return None
            node = _Node(key, value)
            self._map[key] = node
            self._add_front(node)
            evicted = None
            if len(self._map) > self.capacity:
                lru = self.tail.prev
                if lru is not None and lru is not self.head:
                    self._remove(lru)
                    del self._map[lru.key]
                    self.evictions += 1
                    evicted = (lru.key, lru.value)
            return evicted

    def set(self, key: K, value: V) -> None:
        self.put(key, value)

    def __getitem__(self, key: K) -> V:
        value = self.get(key, _MISSING)
        if value is _MISSING:
            raise KeyError(key)
        return value

    def __setitem__(self, key: K, value: V) -> None:
        self.put(key, value)

    def __contains__(self, key: K) -> bool:
        with self._lock:
            return key in self._map

    def __len__(self) -> int:
        with self._lock:
            return len(self._map)

    @property
    def hit_rate(self) -> float:
        total = self.hits + self.misses
        return (self.hits / total) if total else 0.0

    def stats(self) -> dict[str, int | float]:
        return {
            "capacity": self.capacity,
            "size": len(self),
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
            "hit_rate": self.hit_rate,
        }

    def clear(self) -> None:
        with self._lock:
            self._map.clear()
            self.head.next = self.tail
            self.tail.prev = self.head


_MISSING = object()

LRUCacheType = LRUCache


__all__ = ["LRUCache", "LRUCacheType"]
