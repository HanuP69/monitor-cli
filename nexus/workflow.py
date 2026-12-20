"""Checkpointed incident investigation, keyed by incident ID.

Only the Bayesian engine ranks causes. A close call gets one wider trace
window for the operator. A clear diagnosis needs a runbook before it can
produce a proposal. Approval and execution are separate from this graph.
"""

from __future__ import annotations

import logging
import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from nexus_core.engine import ABSTAIN_MARGIN

from . import actions as action_catalogue
from . import diagnosis, knowledge
from .explain import explain
from .investigation import collect

log = logging.getLogger(__name__)


class InvestigationState(TypedDict, total=False):
    """The workflow state. Everything here is needed to *resume*."""

    incident_id: str
    service: str
    symptoms: list[dict[str, Any]]
    topology: dict[str, list[str]]
    evidence: list[dict[str, Any]]
    notes: Annotated[list[str], operator.add]

    round: int
    candidates: dict[str, float]
    priors: dict[str, float]
    root_cause: str | None
    confidence: float | None
    margin: float | None
    abstained: bool
    abstain_reason: str | None
    outcome: str
    knowledge_gap: dict[str, Any] | None
    proposed_action: dict[str, Any] | None
    needs_approval: bool


# ---------------------------------------------------------------------------
# Nodes
# ---------------------------------------------------------------------------

def _load_incident(state: InvestigationState) -> dict[str, Any]:
    from . import db

    with db.connection() as conn:
        row = db.fetch_one(
            conn,
            "SELECT id, service, severity, status, detected_at, summary FROM incidents WHERE id = %s",
            (state["incident_id"],),
        )
    if not row:
        raise LookupError(f"incident {state['incident_id']} does not exist")
    return dict(row)


def node_collect(state: InvestigationState) -> dict[str, Any]:
    """Gather the first round of evidence."""
    incident = _load_incident(state)
    collected = collect(incident, wider=False, round_number=1)

    return {
        "service": collected.service,
        "symptoms": [item.as_row() for item in collected.symptoms],
        "topology": collected.topology,
        "evidence": [item.as_row() for item in collected.evidence],
        "round": 1,
    }


def node_analyse(state: InvestigationState) -> dict[str, Any]:
    """Run the diagnosis over the evidence gathered so far."""
    symptoms = [
        {
            "kind": item.get("kind", "metric"),
            "service": item.get("payload", {}).get("service")
            or item.get("payload", {}).get("target")
            or state["service"],
            "metric": item.get("payload", {}).get("metric", "unknown"),
            "value": item.get("observed_value"),
            "baseline": item.get("baseline_value"),
            "zScore": item.get("payload", {}).get("zScore", 0.0),
            "error": item.get("payload", {}).get("error"),
        }
        for item in state.get("symptoms", [])
        if item.get("payload", {}).get("metric")
    ]

    logs = [
        str(item.get("payload", {}).get("message", ""))
        for item in state.get("symptoms", [])
        if item.get("kind") == "log" and item.get("payload", {}).get("message")
    ]

    # --- grounding -------------------------------------------------------
    # Retrieval identifies the FAILURE PATTERN from the symptoms; the
    # topology identifies the COMPONENT. The retrieved document tells the
    # engine which symptom is the diagnostic one.
    signature, retrieved = _ground(state)

    try:
        verdict = diagnosis.diagnose(
            service=state["service"],
            symptoms=symptoms,
            logs=logs,
            topology=state.get("topology"),
            signature_metrics=signature or None,
        )
    except Exception as exc:
        log.exception("the diagnosis engine failed")
        return {
            "outcome": "failed",
            "abstained": True,
            "abstain_reason": f"the diagnosis engine failed: {exc}",
            "notes": [f"diagnosis failed: {exc}"],
        }

    margin = verdict["margin"]
    update: dict[str, Any] = {
        "candidates": verdict["candidates"],
        "priors": verdict["priors"],
        "root_cause": verdict["rootCause"],
        "confidence": verdict["confidence"],
        "margin": margin,
        "abstained": verdict["abstained"],
        "abstain_reason": verdict["abstainReason"],
        "notes": [],
    }

    if retrieved:
        update["notes"] = [
            f"grounded in '{retrieved.get('title')}' "
            f"(signature metrics: {', '.join(signature) or 'none'})"
        ]

    if verdict["abstained"]:
        close_call = margin is not None and margin < ABSTAIN_MARGIN
        update["outcome"] = "ambiguous" if close_call else "abstained"
        update["notes"].append(f"the engine abstained: {verdict['abstainReason']}")
        return update

    gap = knowledge.knowledge_gap(verdict["rootCause"], state["service"])
    update["outcome"] = "knowledge_gap" if gap else "diagnosed"
    update["knowledge_gap"] = gap
    return update


def node_gather_more(state: InvestigationState) -> dict[str, Any]:
    """Collect more context for escalation without scoring the same symptoms twice."""
    collected = collect(_load_incident(state), wider=True, round_number=2)
    return {
        "outcome": "abstained",
        "abstained": True,
        "evidence": [item.as_row() for item in collected.evidence],
        "round": 2,
        "notes": ["widened the telemetry window for operator review"],
    }


def node_report_gap(state: InvestigationState) -> dict[str, Any]:
    """Record that the system does not know how to handle this cause."""
    gap = state.get("knowledge_gap") or {
        "reason": "no runbook was found",
        "root_cause": state.get("root_cause"),
        "service": state.get("service"),
    }
    return {
        "outcome": "knowledge_gap",
        "abstained": True,
        "abstain_reason": gap.get("reason"),
        "knowledge_gap": gap,
        "notes": ["the investigation stopped at a knowledge gap"],
    }


def node_propose(state: InvestigationState) -> dict[str, Any]:
    """Propose a typed action, or record that none is appropriate."""
    proposal = action_catalogue.propose(
        state.get("root_cause"),
        state.get("service", "unknown"),
        reason=(
            f"diagnosed {state.get('root_cause')} with confidence "
            f"{state.get('confidence')}"
        ),
    )

    if proposal is None:
        return {
            "outcome": "no_action",
            "proposed_action": None,
            "needs_approval": False,
            "notes": ["no catalogue action applies to this cause"],
        }

    return {
        "outcome": "action_proposed",
        "proposed_action": proposal,
        "needs_approval": bool(proposal.get("requires_approval")),
        "notes": [
            f"proposed {proposal['action_name']}"
            + (" (requires human approval)" if proposal.get("requires_approval") else "")
        ],
    }


# ---------------------------------------------------------------------------
# Routing
# ---------------------------------------------------------------------------

def route(state: InvestigationState) -> str:
    """Only a successful, non-abstaining diagnosis can lead to a proposal."""
    outcome = state.get("outcome")
    if outcome == "ambiguous":
        return "gather_more"
    if outcome == "knowledge_gap":
        return "report_gap"
    if outcome == "diagnosed" and not state.get("abstained"):
        return "propose"
    return END


def node_explain(state: InvestigationState) -> dict[str, Any]:
    """The optional model sees a final result and can only append prose."""
    text = explain(state["root_cause"], state["confidence"], state.get("margin"))
    return {"notes": [f"Model summary: {text}"]} if text else {}


# ---------------------------------------------------------------------------
# The graph
# ---------------------------------------------------------------------------

def build_graph(checkpointer=None):
    """Build the investigation graph."""
    builder = StateGraph(InvestigationState)

    builder.add_node("collect", node_collect)
    builder.add_node("analyse", node_analyse)
    builder.add_node("gather_more", node_gather_more)
    builder.add_node("report_gap", node_report_gap)
    builder.add_node("propose", node_propose)
    builder.add_node("explain", node_explain)

    builder.add_edge(START, "collect")
    builder.add_edge("collect", "analyse")

    builder.add_conditional_edges("analyse", route, ["gather_more", "report_gap", "propose", END])
    builder.add_edge("gather_more", END)
    builder.add_edge("report_gap", END)
    builder.add_edge("propose", "explain")
    builder.add_edge("explain", END)

    return builder.compile(checkpointer=checkpointer)


_checkpointer = None
_checkpointer_failed = False
_checkpointer_stack = None


def get_checkpointer(settings=None):
    """The PostgreSQL checkpointer, created once.

    `PostgresSaver.from_conn_string` is a context manager: the saver holds
    a connection pool that has to stay open for as long as the process
    runs, so the context is entered once and held by an `ExitStack` that
    is closed at exit.

    If the checkpointer cannot be created the workflow still runs — it just
    cannot be resumed. That is recorded rather than swallowed: a workflow
    that silently loses its resume capability is worse than one that says
    it has none.
    """
    global _checkpointer, _checkpointer_failed, _checkpointer_stack

    if _checkpointer is not None:
        return _checkpointer
    if _checkpointer_failed:
        return None

    try:
        from contextlib import ExitStack

        from langgraph.checkpoint.postgres import PostgresSaver

        from .config import get_settings

        cfg = settings or get_settings()
        stack = ExitStack()
        saver = stack.enter_context(PostgresSaver.from_conn_string(cfg.database_url))
        saver.setup()
        _checkpointer_stack = stack
        _checkpointer = saver
        log.info("langgraph postgres checkpointer ready")
    except Exception as exc:
        _checkpointer_failed = True
        log.error(
            "the langgraph checkpointer could not be created (%s); the workflow "
            "will run without resume capability", exc,
        )
    return _checkpointer


def close_checkpointer() -> None:
    """Close the checkpointer's connection pool."""
    global _checkpointer, _checkpointer_stack
    if _checkpointer_stack is not None:
        try:
            _checkpointer_stack.close()
        except Exception:  # pragma: no cover - defensive
            pass
    _checkpointer_stack = None
    _checkpointer = None


def run(incident: dict[str, Any], settings=None, thread_id: str | None = None) -> dict[str, Any]:
    """Resume by incident ID so a retry never repeats completed collection."""
    saver = get_checkpointer(settings)
    graph = build_graph(checkpointer=saver)
    incident_id = incident["id"]
    config = {"configurable": {"thread_id": thread_id or incident_id}}
    existing = None
    if saver is not None:
        try:
            existing = saver.get_tuple(config)
        except Exception as exc:
            log.warning("could not read the checkpoint for %s: %s", incident_id, exc)

    if existing is not None:
        log.info(
            "resuming the investigation of %s from its checkpoint", incident_id
        )
        final = graph.invoke(None, config=config)
        return dict(final)

    initial = {
        "incident_id": incident_id,
        "service": incident.get("service", "unknown"),
        "evidence": [],
        "notes": [],
        "round": 0,
    }

    final = graph.invoke(initial, config=config)
    return dict(final)


# ---------------------------------------------------------------------------
# Grounding
# ---------------------------------------------------------------------------

def _ground(state: InvestigationState) -> tuple[list[str], dict[str, Any] | None]:
    """Ground the diagnosis in the knowledge base.

    The query is the **metric names only**. That is a measured decision:
    adding the affected component names to the query pulls the retrieval
    towards documents about those components, which are frequently about the
    wrong fault, and it roughly halves the fault accuracy.

    The corpus encodes the failure pattern; the topology encodes the
    component. Asking the corpus a question it is good at, and asking the
    graph a question it is good at, is what makes the two mechanisms work
    together.
    """
    metrics = sorted({
        str(item.get("payload", {}).get("metric"))
        for item in state.get("symptoms", [])
        if item.get("payload", {}).get("metric")
    })
    if not metrics:
        return [], None

    try:
        documents = knowledge.search(" ".join(metrics), top_k=1)
    except Exception as exc:
        log.warning("knowledge grounding failed: %s", exc)
        return [], None

    if not documents:
        return [], None

    best = documents[0]
    metadata = best.get("metadata") or {}
    if not isinstance(metadata, dict):
        metadata = {}

    return [str(m).lower() for m in (metadata.get("metrics") or [])], best
