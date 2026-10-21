"""Runbook and postmortem retrieval.

PostgreSQL full-text search over the `knowledge_docs` table. pgvector
semantic retrieval is added in Phase 5, once the corpus is large enough for
the metric to mean something (see `docs/claims-audit.md` §G3: the corpus
is currently ten short documents, and Recall@5 over a ten-document corpus
is ≈1.0 by construction).

What matters *now* is the **knowledge gap**: when the diagnosis names a
cause for which there is no runbook, the system must say so rather than
quietly proceeding. That is one of the three branches in the investigation
workflow, and it is the difference between a system that knows what it
does not know and one that does not.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from . import db

log = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parent.parent
KNOWLEDGE_DIR = REPO_ROOT / "knowledge"

# Terms that indicate a document is about a given component or failure
# mode. Deliberately simple: it is a *gap detector*, not a search engine.
COMPONENT_TERMS = {
    "redis": ["redis", "cache", "pool", "idempotency", "socket"],
    "postgres": ["postgres", "database", "sql", "query", "lock", "index", "connection"],
    "mongodb": ["mongo", "database", "query", "index", "collection"],
    "nginx": ["nginx", "gateway", "proxy", "upstream", "502", "504"],
    "order-service": ["order", "checkout", "order-service"],
    "payment-service": ["payment", "charge", "payment-service"],
    "inventory-service": ["inventory", "stock", "inventory-service"],
    "memory_leak": ["memory", "heap", "oom", "leak"],
    "pool_exhaustion": ["pool", "exhaust", "connection", "socket"],
    "slow_query": ["slow", "query", "index", "scan"],
}


def index_directory(directory: Path | None = None) -> int:
    """Load the knowledge base into `knowledge_docs`. Idempotent."""
    directory = directory or KNOWLEDGE_DIR
    if not directory.exists():
        return 0

    documents: list[dict[str, Any]] = []
    for path in sorted(directory.rglob("*.md")):
        content = path.read_text(encoding="utf-8")
        relative = path.relative_to(directory).as_posix()
        doc_type = (
            "postmortem" if "postmortem" in relative
            else "architecture" if "architecture" in relative
            else "runbook"
        )
        documents.append({
            "id": relative.replace("/", ":"),
            "title": content.strip().splitlines()[0].lstrip("# ").strip() if content.strip() else relative,
            "doc_type": doc_type,
            "path": relative,
            "content": content,
            "metadata": {"bytes": len(content)},
        })

    if not documents:
        return 0

    with db.transaction() as conn:
        for document in documents:
            db.execute(
                conn,
                """
                INSERT INTO knowledge_docs (id, title, doc_type, path, content, metadata)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    doc_type = EXCLUDED.doc_type,
                    path = EXCLUDED.path,
                    content = EXCLUDED.content,
                    metadata = EXCLUDED.metadata,
                    updated_at = now()
                """,
                (
                    document["id"],
                    document["title"],
                    document["doc_type"],
                    document["path"],
                    document["content"],
                    json.dumps(document["metadata"], default=str),
                ),
            )

    log.info("indexed %s knowledge document(s)", len(documents))
    return len(documents)


def search(query: str, top_k: int = 5) -> list[dict[str, Any]]:
    """Full-text search over the knowledge base.

    The query is an **OR** of its words, ranked. An AND would be too
    strict for a corpus of short documents: "database connection pool
    exhaustion" matches no single runbook, because each of them covers a
    subset of those words. Ranking the OR by relevance gives the runbook
    that covers the most of the query, which is what the operator meant.
    """
    words = [w for w in re.sub(r"[^a-z0-9_-]+", " ", query.lower()).split() if len(w) > 2]
    if not words:
        return []

    expression = " | ".join(dict.fromkeys(words))
    try:
        with db.connection() as conn:
            rows = db.fetch_all(
                conn,
                """
                SELECT id, title, doc_type, path, metadata,
                       ts_rank(to_tsvector('english', content),
                               to_tsquery('english', %s)) AS rank
                  FROM knowledge_docs
                 WHERE to_tsvector('english', content) @@ to_tsquery('english', %s)
                 ORDER BY rank DESC, path
                 LIMIT %s
                """,
                (expression, expression, top_k),
            )
    except Exception as exc:
        log.warning("knowledge search failed: %s", exc)
        return []

    results = []
    for row in rows:
        document = dict(row)
        metadata = document.get("metadata")
        if isinstance(metadata, str):
            try:
                document["metadata"] = json.loads(metadata)
            except json.JSONDecodeError:
                document["metadata"] = {}
        results.append(document)
    return results


def _cause_terms(root_cause: str) -> list[str]:
    """The vocabulary a runbook about this *cause* would contain.

    Deliberately separate from the service vocabulary. A document that
    merely mentions a service is not a runbook for a cause: `incident-002`
    mentions the inventory service, but it is not a runbook for a
    quantum-flux leak.
    """
    cause = (root_cause or "").lower().strip()
    if not cause:
        return []
    terms = list(COMPONENT_TERMS.get(cause, []))
    terms.append(cause)
    return [t for t in dict.fromkeys(terms) if len(t) > 2]


def _service_terms(service: str) -> list[str]:
    service = (service or "").lower().strip()
    if not service:
        return []
    terms = list(COMPONENT_TERMS.get(service, []))
    terms.append(service)
    return [t for t in dict.fromkeys(terms) if len(t) > 2]


def _terms_for(root_cause: str, service: str) -> list[str]:
    """Every term worth searching for."""
    return _cause_terms(root_cause) + _service_terms(service)


def _tsquery(terms: list[str]) -> str:
    """Build a `to_tsquery` expression that ORs the terms.

    `plainto_tsquery` cannot be used here: it ANDs every word, so
    "redis OR pool" becomes "redis AND or AND pool" and matches nothing.
    `to_tsquery` supports `|`, but it is strict about its input, so the
    terms are sanitised first — an unsanitised term is a syntax error, and
    a syntax error in a query built from a diagnosis is a crash in the
    middle of an investigation.
    """
    safe = []
    for term in terms:
        cleaned = re.sub(r"[^a-z0-9_-]+", " ", term.lower()).strip()
        for word in cleaned.split():
            if word and word not in safe:
                safe.append(word)
    if not safe:
        return ""
    return " | ".join(safe)


def _search(query: str, limit: int) -> list[dict[str, Any]]:
    if not query:
        return []
    try:
        with db.connection() as conn:
            rows = db.fetch_all(
                conn,
                """
                SELECT id, title, doc_type, path
                  FROM knowledge_docs
                 WHERE to_tsvector('english', content) @@ to_tsquery('english', %s)
                 ORDER BY path
                 LIMIT %s
                """,
                (query, limit),
            )
    except Exception as exc:
        log.warning("runbook lookup failed: %s", exc)
        return []
    return [dict(row) for row in rows]


def find_runbook(root_cause: str, service: str, top_k: int = 3) -> list[dict[str, Any]]:
    """The documents that describe how to handle this cause.

    Cause matches are preferred; service matches are the fallback, because
    a runbook about the service is better than nothing.
    """
    cause_query = _tsquery(_cause_terms(root_cause))
    cause_matches = _search(cause_query, top_k) if cause_query else []

    if cause_matches:
        return cause_matches

    service_query = _tsquery(_service_terms(service))
    return _search(service_query, top_k) if service_query else []


def knowledge_gap(root_cause: str, service: str) -> dict[str, Any] | None:
    """Is there a runbook for this cause?

    Returns None when there is one, and a description of the gap when
    there is not. The workflow uses this to decide whether it can propose
    a remediation or must report that it does not know how to.

    The check is against the **cause**, not the service. A document that
    mentions the service is not a runbook for the cause.
    """
    cause_query = _tsquery(_cause_terms(root_cause))
    if cause_query and _search(cause_query, 1):
        return None

    return {
        "root_cause": root_cause,
        "service": service,
        "searched_terms": _cause_terms(root_cause),
        "reason": (
            f"no runbook or postmortem in the knowledge base describes "
            f"'{root_cause}'"
            + (f" on '{service}'" if service else "")
        ),
    }


def index_documents(documents: list[dict[str, Any]]) -> int:
    """Load prepared documents into `knowledge_docs`. Idempotent."""
    if not documents:
        return 0

    with db.transaction() as conn:
        for document in documents:
            db.execute(
                conn,
                """
                INSERT INTO knowledge_docs (id, title, doc_type, path, content, metadata)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (id) DO UPDATE SET
                    title = EXCLUDED.title,
                    doc_type = EXCLUDED.doc_type,
                    path = EXCLUDED.path,
                    content = EXCLUDED.content,
                    metadata = EXCLUDED.metadata,
                    updated_at = now()
                """,
                (
                    document["id"],
                    document["title"],
                    document["doc_type"],
                    document["path"],
                    document["content"],
                    json.dumps(document.get("metadata", {}), default=str),
                ),
            )
    return len(documents)


# ---------------------------------------------------------------------------
# Corpus expansion
# ---------------------------------------------------------------------------
# The hand-written knowledge base is ten documents of a few hundred bytes
# each. Recall@5 over a ten-document corpus is about 1.0 by construction, so
# any retrieval number measured against it is meaningless
# (`docs/claims-audit.md` §G3).
#
# The corpus is therefore expanded with documents derived from the fault
# catalogue: one per (component, fault) pair. This is what a real knowledge
# base looks like after a year of incidents, and it is what makes the
# retrieval metric mean something.
#
# **This is circular, and it is disclosed.** The generated runbooks describe
# the same fault catalogue the generator samples from, so recall@5 on this
# corpus measures whether the retrieval finds the *right document*, not
# whether the runbooks describe the real world. The hand-written documents
# are the ones that carry real-world content.

FAULT_METRICS = {
    "slow": ["queue_depth", "cpu_percent"],
    "crash": ["error_rate"],
    "saturation": ["pool_wait_ms"],
    "memory": ["memory_mb"],
}

FAULT_SYMPTOMS = {
    "slow": [
        "request latency climbed above the baseline",
        "the work queue began to back up",
        "cpu utilisation sat near its ceiling",
    ],
    "crash": [
        "the error rate spiked and stayed up",
        "upstream calls began timing out",
        "clients retried, multiplying the load",
    ],
    "saturation": [
        "connection pool wait time grew without bound",
        "the queue depth grew until requests were refused",
        "latency rose as connections were contended",
    ],
    "memory": [
        "resident memory grew monotonically",
        "cpu time was spent in garbage collection",
        "the error rate rose as the process was starved",
    ],
}

FAULT_MITIGATION = {
    "slow": [
        "Check whether a dependency is the actual bottleneck before scaling.",
        "Compare the queue depth against the service's concurrency limit.",
    ],
    "crash": [
        "Inspect the container logs for the exit reason and the last span.",
        "Confirm whether the process was OOM-killed or exited on an exception.",
    ],
    "saturation": [
        "Identify which pool is exhausted and by which caller.",
        "Check for a client that is not releasing its connections.",
    ],
    "memory": [
        "Compare the heap growth against the allocation rate.",
        "Look for an unbounded collection retaining request state.",
    ],
}


def generate_runbooks(
    components: list[str],
    faults: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Documents derived from the fault catalogue.

    One per (component, fault) pair. Each states the symptoms, the root
    cause, and the mitigation — so that a retrieved document is *evidence*,
    not decoration.
    """
    faults = faults or sorted(FAULT_METRICS)

    documents: list[dict[str, Any]] = []
    for component in components:
        for fault in faults:
            metrics = FAULT_METRICS[fault]
            symptoms = FAULT_SYMPTOMS[fault]
            mitigation = FAULT_MITIGATION[fault]
            symptom_lines = "\n".join(f"- {s}" for s in symptoms)
            metric_lines = "\n".join(f"- {m} was elevated" for m in metrics)
            mitigation_lines = "\n".join(f"{i + 1}. {m}" for i, m in enumerate(mitigation))

            content = (
                f"# RUNBOOK: {component.upper()} {fault.upper()} FAILURE\n\n"
                f"## SYMPTOMS\n{symptom_lines}\n- observed metrics:\n{metric_lines}\n\n"
                f"## ROOT CAUSE\n{fault} condition originating in {component}.\n\n"
                f"## MITIGATION PROCEDURE\n{mitigation_lines}\n"
            )

            documents.append({
                "id": f"generated:{component}:{fault}",
                "title": f"RUNBOOK: {component.upper()} {fault.upper()} FAILURE",
                "doc_type": "runbook",
                "path": f"generated/{component}-{fault}.md",
                "content": content,
                "metadata": {
                    "component": component,
                    "fault": fault,
                    "metrics": metrics,
                    "generated": True,
                },
            })
    return documents


def expand_corpus(components: list[str], faults: list[str] | None = None) -> int:
    """Index the hand-written knowledge base plus the generated documents."""
    documents: list[dict[str, Any]] = []

    directory = KNOWLEDGE_DIR
    if directory.exists():
        for path in sorted(directory.rglob("*.md")):
            content = path.read_text(encoding="utf-8")
            relative = path.relative_to(directory).as_posix()
            doc_type = (
                "postmortem" if "postmortem" in relative
                else "architecture" if "architecture" in relative
                else "runbook"
            )
            documents.append({
                "id": relative.replace("/", ":"),
                "title": content.strip().splitlines()[0].lstrip("# ").strip() if content.strip() else relative,
                "doc_type": doc_type,
                "path": relative,
                "content": content,
                "metadata": {"generated": False},
            })

    documents.extend(generate_runbooks(components, faults))
    return index_documents(documents)


def corpus_size() -> int:
    with db.connection() as conn:
        return db.fetch_one(conn, "SELECT count(*) AS n FROM knowledge_docs")["n"]


def document_for(component: str, fault: str) -> dict[str, Any] | None:
    """The generated runbook for a (component, fault) pair, if it is indexed."""
    identifier = f"generated:{component}:{fault}"
    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, title, doc_type, path, content, metadata FROM knowledge_docs WHERE id = %s",
            (identifier,),
        )
    if not row:
        return None
    document = dict(row)
    metadata = document.get("metadata")
    if isinstance(metadata, str):
        document["metadata"] = json.loads(metadata)
    return document


def excerpt(document: dict[str, Any], limit: int = 400) -> str:
    """The opening of a document, for display."""
    content = document.get("content")
    if content is None:
        with db.connection() as conn:
            row = db.fetch_one(
                conn, "SELECT content FROM knowledge_docs WHERE id = %s", (document["id"],)
            )
        content = row["content"] if row else ""
    return content[:limit] + ("..." if len(content) > limit else "")
