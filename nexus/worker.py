"""The investigation worker.

The worker consumes jobs from Redis Streams and investigates them.

## The ordering that matters

    claim -> investigate -> persist (durably) -> acknowledge

The acknowledgement comes **last**, and only after the result has been
committed to PostgreSQL. If the worker dies at any point before the ack,
the message is redelivered and the work is redone. That is at-least-once
delivery, and it is safe because:

* the investigation is read-only, so redoing it costs time but changes
  nothing;
* the write is idempotent, guarded by `processed_events`, so redoing it
  does not duplicate a diagnosis;
* the lease's fencing token means a slow worker cannot overwrite the
  result of a worker that took over from it (ADR 0005).

Acknowledging before persisting would be exactly backwards: the job would
be gone and the incident would never be investigated, and nothing would
report it.

## Idempotency

Every event carries the id of the outbox row that produced it. That id is
inserted into `processed_events` **in the same transaction** as the
diagnosis. A duplicate delivery finds the row already there, does nothing,
and acknowledges.

## Leases and fencing

An investigation may take longer than the lease. Another worker may
therefore take the lease over. The lease's `lease_epoch` is a fencing
token: it increments on every acquisition, and every write presents the
epoch it was given. A worker whose lease expired writes **zero rows**, and
discards its result. A stale worker can never overwrite a newer one.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from typing import Any

from . import bus, db
from .config import get_settings
from .os_core.readers_writers import ReadWriteLock
from .os_core.producer_consumer import BoundedBuffer
from .patterns.strategy import DiagnosisContext, BayesianDiagnosisStrategy

log = logging.getLogger(__name__)

# How many times a message may be delivered before it is dead-lettered.
MAX_DELIVERIES = 5

# How long an investigation may hold the lease.
LEASE_SECONDS = 60


def _worker_identity() -> str:
    return f"{socket.gethostname()}:{getattr(__import__('os'), 'getpid', lambda: 0)()}"


class LeaseLost(RuntimeError):
    """The investigation lease was taken over while we were working."""


class InvestigationWorker:
    """Consumes incident jobs and investigates them."""

    def __init__(self, name: str | None = None, settings=None,
                 max_ticks: int | None = None, block_ms: int = 1000):
        self.settings = settings or get_settings()
        self.name = name or self.settings.worker_name
        self.stream = self.settings.job_stream
        self.group = self.settings.consumer_group
        self.max_ticks = max_ticks
        self.block_ms = block_ms

        self.processed = 0
        self.skipped = 0
        self.failed = 0
        self.dead_lettered = 0

        # Standard-curriculum primitives (Love Babbar OS + LLD Strategy).
        self.incident_registry_lock = ReadWriteLock()
        self.telemetry_buffer = BoundedBuffer(capacity=1024)
        self.diagnosis_context = DiagnosisContext(BayesianDiagnosisStrategy())

    # -- group -------------------------------------------------------------

    def ensure_group(self) -> bool:
        """Create the consumer group if it does not exist."""
        created = bus.ensure_group(self.stream, self.group, self.settings)
        if created:
            log.info("created consumer group %s on %s", self.group, self.stream)
        return created

    # -- leases ------------------------------------------------------------

    def acquire_lease(self, conn, incident_id: str) -> int | None:
        """Take the investigation lease. Returns the fencing token."""
        row = db.fetch_one(
            conn,
            """
            UPDATE incidents
               SET lease_owner = %s,
                   lease_expires_at = now() + (%s || ' seconds')::interval,
                   lease_epoch = lease_epoch + 1,
                   updated_at = now()
             WHERE id = %s
               AND (lease_expires_at IS NULL OR lease_expires_at < now())
            RETURNING lease_epoch
            """,
            (self.name, str(LEASE_SECONDS), incident_id),
        )
        return int(row["lease_epoch"]) if row else None

    # -- processing --------------------------------------------------------

    def process(self, message_id: str, fields: dict[str, Any]) -> bool:
        """Process one message. Returns True if it was handled.

        The message is *not* acknowledged here — that happens in `run`, and
        only after a durable write.
        """
        event_id = fields.get("id") or fields.get("event_id")
        incident_id = fields.get("incident_id") or fields.get("aggregate_id")

        if not incident_id:
            log.error("message %s has no incident id", message_id)
            self.failed += 1
            return False

        # Already done? The idempotency check is cheap and happens before
        # the expensive part.
        with db.connection() as conn:
            existing = db.fetch_one(
                conn,
                "SELECT event_id FROM processed_events WHERE event_id = %s",
                (event_id,),
            )
        if existing:
            log.info("event %s was already processed; skipping", event_id)
            self.skipped += 1
            return True

        with db.connection() as conn:
            incident = db.fetch_one(
                conn,
                "SELECT id, service, severity, status, detected_at, summary "
                "FROM incidents WHERE id = %s",
                (incident_id,),
            )

        if not incident:
            log.warning("incident %s does not exist; acknowledging", incident_id)
            with db.transaction() as conn:
                db.execute(
                    conn,
                    "INSERT INTO processed_events (event_id, incident_id, worker) "
                    "VALUES (%s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
                    (event_id, incident_id, self.name),
                )
            self.skipped += 1
            return True

        if incident["status"] in {"RESOLVED", "CLOSED"}:
            log.info("incident %s is already closed; acknowledging", incident_id)
            with db.transaction() as conn:
                db.execute(
                    conn,
                    "INSERT INTO processed_events (event_id, incident_id, worker) "
                    "VALUES (%s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
                    (event_id, incident_id, self.name),
                )
            self.skipped += 1
            return True

        # Take the lease. If another worker holds it, we leave the message
        # pending rather than fighting over it.
        with db.transaction() as conn:
            epoch = self.acquire_lease(conn, incident_id)

        if epoch is None:
            log.info("incident %s is leased by another worker; leaving it pending", incident_id)
            return False

        # --- the investigation ---------------------------------------------
        # The workflow is checkpointed in PostgreSQL, so a worker that dies
        # mid-investigation resumes from the last checkpoint rather than
        # starting again (ADR 0004).
        try:
            result = self.run_workflow(dict(incident))
        except Exception as exc:
            log.exception("investigation of %s failed", incident_id)
            self.failed += 1
            self._record_failure(incident_id, event_id, str(exc))
            return False

        # --- persist (durably) --------------------------------------------
        if not self.persist(incident_id, event_id, epoch, result):
            # The lease was lost while we were investigating. Our result is
            # stale and must not overwrite the newer worker's.
            log.warning("lease lost for incident %s; discarding the result", incident_id)
            self.failed += 1
            return False

        self.processed += 1
        log.info(
            "investigated %s: outcome=%s root_cause=%s (confidence %s) rounds=%s",
            incident_id, result.get("outcome"), result.get("root_cause"),
            result.get("confidence"), result.get("round"),
        )
        return True

    def run_workflow(self, incident: dict[str, Any]) -> dict[str, Any]:
        """Run the checkpointed investigation workflow."""
        from . import workflow

        return workflow.run(incident, settings=self.settings)

    def persist(self, incident_id: str, event_id: str, epoch: int, result: dict[str, Any]) -> bool:
        """Write the investigation result. Returns False if the lease was lost."""
        outcome = result.get("outcome")
        abstained = bool(result.get("abstained")) or outcome in {
            "knowledge_gap", "failed", "ambiguous"
        }

        if outcome == "action_proposed" and result.get("needs_approval"):
            status = "AWAITING_APPROVAL"
        elif abstained:
            status = "ESCALATED"
        else:
            status = "DIAGNOSED"

        with db.transaction() as conn:
            # The idempotency marker and the result are committed together.
            # If the marker is already there, another worker got there first.
            inserted = db.execute(
                conn,
                "INSERT INTO processed_events (event_id, incident_id, worker) "
                "VALUES (%s, %s, %s) ON CONFLICT (event_id) DO NOTHING",
                (event_id, incident_id, self.name),
            )
            if inserted == 0:
                log.info("event %s was processed concurrently; nothing to do", event_id)
                self.skipped += 1
                return True

            # The fencing check. A stale worker writes zero rows here.
            updated = db.execute(
                conn,
                """
                UPDATE incidents
                   SET status = %s,
                       summary = %s,
                       lease_owner = NULL,
                       lease_expires_at = NULL,
                       updated_at = now()
                 WHERE id = %s AND lease_epoch = %s
                """,
                (status, self._summary(result), incident_id, epoch),
            )
            if updated == 0:
                # The lease was lost. Roll the whole transaction back so the
                # idempotency marker is not committed for work we did not do.
                raise LeaseLost(incident_id)

            db.execute(
                conn,
                """
                INSERT INTO diagnoses
                    (incident_id, engine_version, method, root_cause, abstained,
                     abstain_reason, confidence, margin, hypothesis_space, priors,
                     candidates, explanation)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    incident_id,
                    "0.2.0",
                    "topology_weighted_evidence",
                    result.get("root_cause"),
                    abstained,
                    result.get("abstain_reason"),
                    result.get("confidence"),
                    result.get("margin"),
                    json.dumps(sorted((result.get("candidates") or {}).keys())),
                    json.dumps(result.get("priors") or {}),
                    json.dumps(result.get("candidates") or {}),
                    self._explanation(result),
                ),
            )

            for item in result.get("evidence") or []:
                observed_at = item.get("observed_at")
                db.execute(
                    conn,
                    """
                    INSERT INTO evidence
                        (incident_id, kind, source, observed_at, observed_value,
                         baseline_value, unit, payload)
                    VALUES (%s, %s, %s, COALESCE(%s::timestamptz, now()), %s, %s, %s, %s)
                    """,
                    (
                        incident_id,
                        item.get("kind", "unknown"),
                        item.get("source", "unknown"),
                        observed_at,
                        item.get("observed_value"),
                        item.get("baseline_value"),
                        item.get("unit"),
                        json.dumps(item.get("payload") or {}, default=str),
                    ),
                )

            proposal = result.get("proposed_action")
            if proposal:
                self._record_action(conn, incident_id, proposal)

            db.execute(
                conn,
                "INSERT INTO incident_timeline (incident_id, event, detail) VALUES (%s, %s, %s)",
                (incident_id, f"INVESTIGATION_{outcome.upper()}", self._explanation(result)),
            )

        return True

    @staticmethod
    def _summary(result: dict[str, Any]) -> str:
        parts = [f"outcome={result.get('outcome')}"]
        if result.get("root_cause"):
            parts.append(f"root_cause={result['root_cause']}")
        if result.get("confidence") is not None:
            parts.append(f"confidence={result['confidence']:.3f}")
        if result.get("margin") is not None:
            parts.append(f"margin={result['margin']:.3f}")
        if result.get("round"):
            parts.append(f"rounds={result['round']}")
        return "; ".join(parts)[:500]

    @staticmethod
    def _explanation(result: dict[str, Any]) -> str:
        lines: list[str] = []
        outcome = result.get("outcome")

        if outcome == "knowledge_gap":
            gap = result.get("knowledge_gap") or {}
            lines.append(gap.get("reason", "no runbook was found for this cause"))
        elif outcome == "ambiguous":
            lines.append(
                f"the evidence did not separate the candidates "
                f"(margin {result.get('margin')}) after {result.get('round')} round(s)"
            )
        elif result.get("root_cause"):
            lines.append(
                f"{result['root_cause']} ranked first over "
                f"{len(result.get('candidates') or {})} candidates with confidence "
                f"{result.get('confidence')}"
            )
        else:
            lines.append(f"the investigation ended with outcome '{outcome}'")

        for note in result.get("notes") or []:
            lines.append(str(note))
        return " | ".join(lines)[:1000]

    @staticmethod
    def _record_action(conn, incident_id: str, proposal: dict[str, Any]) -> None:
        """Record a proposed action. It is *proposed*, not executed.

        Phase 6 adds the executor and the approval gate. Recording it now
        means the proposal is auditable, and it is what the workflow's
        "needs a human" branch produces.
        """
        import hashlib

        action_name = proposal.get("action_name")
        if not action_name:
            return

        attempt = 1
        with conn.cursor() as cur:
            cur.execute(
                "SELECT count(*) AS n FROM actions WHERE incident_id = %s AND action_name = %s",
                (incident_id, action_name),
            )
            attempt = int(cur.fetchone()["n"]) + 1

        action_id = hashlib.sha256(
            f"{incident_id}|{action_name}|{attempt}".encode()
        ).hexdigest()

        db.execute(
            conn,
            """
            INSERT INTO actions
                (action_id, incident_id, action_name, parameters, status, proposed_by)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (action_id) DO NOTHING
            """,
            (
                action_id,
                incident_id,
                action_name,
                json.dumps(proposal.get("parameters") or {}, default=str),
                "PENDING_APPROVAL" if proposal.get("requires_approval") else "PROPOSED",
                "nexus",
            ),
        )

    def _record_failure(self, incident_id: str, event_id: str, error: str) -> None:
        """Record a failed investigation for the reliability report."""
        try:
            with db.transaction() as conn:
                db.execute(
                    conn,
                    """
                    INSERT INTO dead_letters (event_id, incident_id, stream, payload, attempts, last_error)
                    VALUES (%s, %s, %s, %s, 1, %s)
                    """,
                    (event_id, incident_id, self.stream, json.dumps({"incident_id": incident_id}), error[:500]),
                )
        except Exception:  # pragma: no cover - defensive
            log.exception("could not record the failure")

    # -- dead letters ------------------------------------------------------

    def dead_letter(self, message_id: str, fields: dict[str, Any], reason: str) -> None:
        """Move a repeatedly failing job to the dead-letter stream."""
        try:
            bus.dead_letter(
                self.settings.dlq_stream,
                {
                    "id": fields.get("id", message_id),
                    "incident_id": fields.get("incident_id", ""),
                    "reason": reason[:500],
                    "payload": fields.get("payload", "{}"),
                },
                self.settings,
            )
            with db.transaction() as conn:
                db.execute(
                    conn,
                    """
                    INSERT INTO dead_letters (event_id, incident_id, stream, payload, attempts, last_error)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    """,
                    (
                        fields.get("id", message_id),
                        fields.get("incident_id", ""),
                        self.stream,
                        json.dumps(fields.get("payload", "{}")),
                        MAX_DELIVERIES,
                        reason[:500],
                    ),
                )
            self.dead_lettered += 1
            log.error("dead-lettered %s: %s", fields.get("id", message_id), reason)
        except Exception:  # pragma: no cover - defensive
            log.exception("could not dead-letter %s", message_id)

    # -- the loop ----------------------------------------------------------

    def deliveries(self, message_id: str) -> int:
        """How many times has this message been delivered to the group?"""
        try:
            client = bus.get_client(self.settings)
            entries = client.xpending_range(self.stream, self.group, message_id, message_id, 1)
            if entries:
                return int(entries[0].get("times_delivered", 1))
        except Exception:
            return 1
        return 1

    def reclaim_stale(self) -> list[tuple[str, dict]]:
        """Reclaim messages abandoned by a worker that died.

        A message that was delivered but never acknowledged sits in the
        group's pending entries list. Once it has been idle for longer
        than the claim timeout, another consumer may claim it.

        This is the difference between *redelivery* and *recovery*.
        Redelivery happens because a consumer asked for a message again.
        Recovery happens because the previous owner stopped asking — which
        is what a killed worker looks like from the group's point of view.
        """
        messages = bus.claim_stale(
            self.stream, self.group, self.name,
            min_idle_ms=self.settings.claim_idle_ms,
            settings=self.settings,
        )
        if messages:
            log.info(
                "reclaimed %s message(s) abandoned by a dead consumer", len(messages)
            )
        return messages

    def run(self) -> None:
        """Consume and process until stopped."""
        self.ensure_group()
        log.info("worker %s started on %s/%s", self.name, self.stream, self.group)

        ticks = 0
        while self.max_ticks is None or ticks < self.max_ticks:
            ticks += 1

            # The group must exist before every read. Redis can be
            # restarted (the outage scenario does exactly that), and when it
            # comes back the stream and the group are gone. Recreating the
            # group is safe: it starts reading from the beginning, and the
            # processed-events table makes the re-read a no-op.
            try:
                self.ensure_group()
            except Exception as exc:
                log.warning("could not ensure the consumer group: %s", exc)
                time.sleep(1.0)
                continue

            # Recovery first: a dead worker's message is older than any new
            # one, and the incident has been waiting longest.
            try:
                messages = self.reclaim_stale()
            except Exception as exc:
                log.warning("reclaim failed: %s", exc)
                messages = []

            if not messages:
                try:
                    messages = bus.read_new(
                        self.stream, self.group, self.name,
                        count=10, block_ms=self.block_ms, settings=self.settings,
                    )
                except Exception as exc:
                    log.warning("read failed: %s", exc)
                    messages = []

            if not messages:
                continue

            for message_id, fields in messages:
                if self.settings.chaos_crash_after_read:
                    # Die the instant the job has been read, before any
                    # work on it. The job is now delivered-but-unacknowledged
                    # and unprocessed — which is exactly the state a
                    # SIGKILL leaves behind.
                    log.error(
                        "[chaos] crashing after reading the job but before "
                        "investigating it, on purpose"
                    )
                    os._exit(9)

                try:
                    handled = self.process(message_id, fields)
                except LeaseLost:
                    log.warning("lease lost for %s; leaving the message pending", message_id)
                    continue
                except Exception as exc:
                    log.exception("processing %s failed", message_id)
                    self.failed += 1
                    handled = False

                if handled:
                    # Acknowledge only after the result is durable.
                    if self.settings.chaos_crash_after_persist:
                        log.error(
                            "[chaos] crashing after persisting but before "
                            "acknowledging, on purpose"
                        )
                        os._exit(9)
                    bus.acknowledge(self.stream, self.group, message_id, self.settings)
                else:
                    deliveries = self.deliveries(message_id)
                    if deliveries >= MAX_DELIVERIES:
                        self.dead_letter(message_id, fields, f"delivered {deliveries} times")
                        bus.acknowledge(self.stream, self.group, message_id, self.settings)

        log.info(
            "worker %s stopped (processed=%s skipped=%s failed=%s dead_lettered=%s)",
            self.name, self.processed, self.skipped, self.failed, self.dead_lettered,
        )
