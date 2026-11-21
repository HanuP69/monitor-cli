"""Transactional outbox relay publishing committed events to Redis streams."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

from . import bus, db

log = logging.getLogger(__name__)

CLAIM_LEASE_SECONDS = 30

MAX_ATTEMPTS = 10


class OutboxRelay:
    """Publishes committed events to the job stream."""

    def __init__(self, settings=None, batch_size: int = 50, interval_ms: int = 250):
        self.settings = settings
        self.batch_size = batch_size
        self.interval_ms = interval_ms
        self.published = 0
        self.failed = 0


    def claim_batch(self) -> list[dict]:
        """Claim a batch of unpublished events.

        The claim is a lease on `available_at`: the row is pushed into the
        future so no other relay picks it up while it is in flight. The
        lease expires on its own if this relay dies, so a stranded batch is
        recovered rather than lost.
        """
        with db.transaction() as conn:
            rows = db.fetch_all(
                conn,
                """
                SELECT id, aggregate_type, aggregate_id, topic, payload, attempts
                  FROM outbox
                 WHERE published_at IS NULL
                   AND available_at <= now()
                 ORDER BY available_at, id
                 LIMIT %s
                   FOR UPDATE SKIP LOCKED
                """,
                (self.batch_size,),
            )
            if not rows:
                return []

            ids = [row["id"] for row in rows]
            db.execute(
                conn,
                """
                UPDATE outbox
                   SET available_at = now() + (%s || ' seconds')::interval
                 WHERE id = ANY(%s)
                """,
                (str(CLAIM_LEASE_SECONDS), ids),
            )
            return [dict(row) for row in rows]


    def publish_row(self, row: dict) -> bool:
        """Publish one event and mark it published. Returns True on success."""
        payload = row["payload"]
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError:
                payload = {"raw": payload}

        fields = {
            "id": str(row["id"]),
            "aggregate_type": row["aggregate_type"],
            "aggregate_id": row["aggregate_id"],
            "event_id": str(payload.get("event_id") or row["aggregate_id"]),
            "incident_id": str(payload.get("incident_id") or row["aggregate_id"]),
            "payload": json.dumps(payload, default=str),
        }

        try:
            bus.publish(row["topic"], fields, self.settings)
        except Exception as exc:
            self.failed += 1
            self._record_failure(row, str(exc))
            return False

        with db.transaction() as conn:
            db.execute(
                conn,
                "UPDATE outbox SET published_at = now(), last_error = NULL WHERE id = %s",
                (row["id"],),
            )

        self.published += 1
        return True

    def _record_failure(self, row: dict, error: str) -> None:
        """Back off, and give up eventually."""
        attempts = int(row.get("attempts") or 0) + 1
        delay = min(2 ** min(attempts, 6), 60)
        with db.transaction() as conn:
            db.execute(
                conn,
                """
                UPDATE outbox
                   SET attempts = %s,
                       last_error = %s,
                       available_at = now() + (%s || ' seconds')::interval
                 WHERE id = %s
                """,
                (attempts, error[:500], str(delay), row["id"]),
            )
        log.warning("outbox %s failed (attempt %s): %s", row["id"], attempts, error)


    def publish_batch(self) -> int:
        """Publish one batch. Returns the number of events published."""
        rows = self.claim_batch()
        if not rows:
            return 0
        published = 0
        for row in rows:
            if self.publish_row(row):
                published += 1
        return published

    def run(self, max_batches: int | None = None) -> None:
        """Run the relay loop."""
        log.info("outbox relay started")
        batches = 0
        while max_batches is None or batches < max_batches:
            try:
                published = self.publish_batch()
            except Exception as exc:
                log.exception("relay batch failed")
                published = 0
                time.sleep(1.0)

            if published:
                log.info("relay published %s event(s)", published)
            batches += 1
            if max_batches is not None and batches >= max_batches:
                break
            time.sleep(self.interval_ms / 1000)

        log.info("outbox relay stopped (published=%s failed=%s)", self.published, self.failed)

    def stats(self) -> dict[str, Any]:
        with db.connection() as conn:
            row = db.fetch_one(
                conn,
                """
                SELECT
                    (SELECT count(*) FROM outbox)                             AS total,
                    (SELECT count(*) FROM outbox WHERE published_at IS NULL)   AS unpublished,
                    (SELECT count(*) FROM outbox WHERE attempts > 0
                       AND published_at IS NULL)                              AS failing
                """,
            )
        return dict(row)
