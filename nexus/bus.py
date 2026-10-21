"""The only module in NEXUS that talks to Redis.

Redis holds two things: **sessions** (transient operator identity) and
**job delivery** (Redis Streams, ADR 0002). It holds no durable business
state — everything in here is reconstructible from PostgreSQL, which is why a
Redis flush loses operator sessions but no incidents.

The session implementation deliberately reproduces the baseline semantics
exactly (`backend/gateway/redis.js`): a 32-byte random id, a JSON payload,
a 24-hour TTL, and a sliding expiry that is refreshed on every read. The
port must not change this, or existing credentials and sessions would break
for no benefit (ADR 0010).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from datetime import datetime
from typing import Any, Iterator

import redis

from .config import Settings, get_settings

log = logging.getLogger(__name__)

SESSION_PREFIX = "session:"

_client: redis.Redis | None = None
_client_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Client lifecycle
# ---------------------------------------------------------------------------

def get_client(settings: Settings | None = None) -> redis.Redis:
    """Return the process-wide Redis client, creating it on first use."""
    global _client
    if _client is not None:
        return _client

    with _client_lock:
        if _client is None:
            cfg = settings or get_settings()
            _client = redis.Redis.from_url(
                cfg.redis_url,
                decode_responses=True,
                socket_connect_timeout=5,
                socket_timeout=5,
                health_check_interval=30,
            )
    return _client


def close_client() -> None:
    global _client
    with _client_lock:
        if _client is not None:
            try:
                _client.close()
            finally:
                _client = None


def health() -> dict:
    try:
        get_client().ping()
        return {"state": "UP"}
    except redis.RedisError as exc:
        return {"state": "DOWN", "error": str(exc)}


# ---------------------------------------------------------------------------
# Sessions
# ---------------------------------------------------------------------------

def _json_safe(value: Any) -> Any:
    """Coerce a database value into something `json.dumps` accepts."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def create_session(user: dict[str, Any], settings: Settings | None = None) -> str:
    """Create an operator session and return its opaque id."""
    cfg = settings or get_settings()
    session_id = secrets.token_hex(32)
    payload = {
        "userId": str(user["id"]),
        "email": user["email"],
        "name": user["name"],
        "role": user["role"],
        "createdAt": _json_safe(user.get("created_at")),
    }
    get_client(cfg).setex(
        f"{SESSION_PREFIX}{session_id}",
        cfg.session_ttl_seconds,
        json.dumps(payload),
    )
    return session_id


def get_session(session_id: str | None, settings: Settings | None = None) -> dict | None:
    """Read a session and refresh its TTL (sliding expiry)."""
    if not session_id:
        return None
    cfg = settings or get_settings()
    client = get_client(cfg)
    key = f"{SESSION_PREFIX}{session_id}"
    raw = client.get(key)
    if raw is None:
        return None
    client.expire(key, cfg.session_ttl_seconds)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def destroy_session(session_id: str | None, settings: Settings | None = None) -> int:
    if not session_id:
        return 0
    return int(get_client(settings).delete(f"{SESSION_PREFIX}{session_id}"))


# ---------------------------------------------------------------------------
# Streams
# ---------------------------------------------------------------------------

def ensure_group(stream: str, group: str, settings: Settings | None = None) -> bool:
    """Create the consumer group if it does not exist.

    Returns True if the group was created by this call. MKSTREAM is used so
    the group exists before the first message is published, which closes a
    race where a published message would otherwise be invisible to the
    group.
    """
    cfg = settings or get_settings()
    client = get_client(cfg)
    try:
        client.xgroup_create(stream, group, id="0", mkstream=True)
        return True
    except redis.ResponseError as exc:
        if "BUSYGROUP" in str(exc):
            return False
        raise


def publish(stream: str, fields: dict[str, str], settings: Settings | None = None) -> str:
    """Publish one message and return its stream id."""
    return get_client(settings).xadd(stream, fields)


def read_new(stream: str, group: str, consumer: str, count: int = 1,
             block_ms: int = 1000, settings: Settings | None = None) -> list[tuple[str, dict]]:
    """Read messages that have never been delivered to this group."""
    result = get_client(settings).xreadgroup(
        group, consumer, {stream: ">"}, count=count, block=block_ms
    )
    if not result:
        return []
    _stream_name, entries = result[0]
    return [(entry_id, fields) for entry_id, fields in entries]


def read_pending(stream: str, group: str, consumer: str, count: int = 1,
                 start_id: str = "0", settings: Settings | None = None) -> list[tuple[str, dict]]:
    """Read messages that were delivered but never acknowledged."""
    result = get_client(settings).xreadgroup(
        group, consumer, {stream: start_id}, count=count
    )
    if not result:
        return []
    _stream_name, entries = result[0]
    return [(entry_id, fields) for entry_id, fields in entries]


def acknowledge(stream: str, group: str, message_id: str, settings: Settings | None = None) -> int:
    return int(get_client(settings).xack(stream, group, message_id))


def claim_stale(stream: str, group: str, consumer: str, min_idle_ms: int,
                start_id: str = "0-0", count: int = 10,
                settings: Settings | None = None) -> list[tuple[str, dict]]:
    """Reclaim messages abandoned by a dead consumer (XAUTOCLAIM).

    This is the mechanism that makes a killed worker's message recoverable.
    A message that was delivered but never acknowledged sits in the group's
    pending entries list; once it has been idle for longer than
    `min_idle_ms`, another consumer may claim it.

    The idle timeout is what distinguishes this from the ordinary
    at-least-once redelivery: a redelivery happens because the consumer
    *asked* for it, whereas a claim happens because the previous owner
    stopped asking.
    """
    result = get_client(settings).xautoclaim(
        stream, group, consumer, min_idle_ms, start_id, count=count
    )
    # redis-py returns [next_start_id, [(id, fields)], [deleted_ids]].
    # The container type varies between versions — it is a tuple in some and
    # a list in others — so the shape is checked by content rather than by
    # type. Getting this wrong unpacks the whole three-element result as if
    # it were a list of message pairs, which fails at the first message.
    entries = result
    if isinstance(result, (list, tuple)) and len(result) >= 2 \
            and isinstance(result[1], (list, tuple)):
        entries = result[1]

    messages = []
    for entry in entries or []:
        if isinstance(entry, (list, tuple)) and len(entry) == 2:
            messages.append((entry[0], entry[1]))
    return messages


def pending_count(stream: str, group: str, settings: Settings | None = None) -> int:
    """How many messages are delivered-but-unacknowledged."""
    try:
        info = get_client(settings).xpending(stream, group)
    except redis.ResponseError:
        return 0
    if isinstance(info, dict):
        return int(info.get("pending", 0))
    return int(info[0]) if info else 0


def stream_length(stream: str, settings: Settings | None = None) -> int:
    return int(get_client(settings).xlen(stream))


def dead_letter(dlq_stream: str, fields: dict[str, str], settings: Settings | None = None) -> str:
    """Record a permanently failed job."""
    return publish(dlq_stream, fields, settings)


# ---------------------------------------------------------------------------
# Leases
# ---------------------------------------------------------------------------
# Leases live in PostgreSQL, not Redis, because a lease that must survive a
# Redis flush is not a lease. See ADR 0005.


def worker_identity() -> str:
    """A stable identity for this worker process."""
    return f"{os.uname().nodename if hasattr(os, 'uname') else 'host'}:{os.getpid()}"


def iter_messages(stream: str, group: str, consumer: str,
                  settings: Settings | None = None) -> Iterator[tuple[str, dict]]:
    """Blocking iterator over new messages. Convenience for the worker loop."""
    while True:
        for message in read_new(stream, group, consumer, settings=settings):
            yield message
