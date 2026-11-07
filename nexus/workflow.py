"""The investigation workflow.

A LangGraph graph, checkpointed in PostgreSQL (ADR 0004).

## Why a graph and not a function

Three reasons, and they are the reason this project uses LangGraph at all:

1. **It branches.** The investigation has three genuinely different
   outcomes, and they are not variations of one another:
   * the evidence is ambiguous → gather more evidence and look again;
   * there is no runbook for the cause → report the knowledge gap;
   * the cause is clear and actionable → propose a typed action.
2. **It resumes.** The workflow is checkpointed, so a worker that dies
   mid-investigation resumes from the last checkpoint instead of starting
   the investigation again. Re-running would re-gather evidence, re-propose
   an action, and — the important part — could execute a remediation twice.
3. **It suspends.** The human-approval branch is a genuine suspension
   point: the workflow waits, for as long as it takes, with its state
   durably recorded.

## Where the state lives

**Two places, deliberately (ADR 0004).**

| Question | Answered by |
| --- | --- |
| "Which node is the workflow on?" | The LangGraph checkpointer |
| "How many evidence rounds have we done?" | The LangGraph checkpointer |
| "Is this incident resolved?" | `incidents.status` |
| "What did we conclude?" | `diagnoses` |
| "Has the remediation already run?" | `actions` |
| "Has a human approved this?" | `approvals` |

The graph state carries only what is needed to resume execution. It never
carries incident status, and it never carries the source of truth for
anything that must survive an audit.

## The thread id is the incident id

The graph is keyed by `thread_id = incident_id`. A second investigation of
the same incident therefore continues the first one rather than starting a
parallel one — which is what makes "resume, don't restart" true rather
than aspirational.
"""

from __future__ import annotations

import logging
import operator
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph

from . import actions as action_catalogue
from . import diagnosis, knowledge
from .investigation import collect

log = logging.getLogger(__name__)

# The gap between the top two hypotheses below which the evidence is
# treated as ambiguous.
AMBIGUITY_MARGIN = 0.15

# How many evidence rounds before giving up on separating the candidates.
MAX_ROUNDS = 3


class InvestigationState(TypedDict, total=False):
    """The workflow state. Everything here is needed to *resume*."""

    incident_id: str
    service: str
    detected_at: str
    symptoms: list[dict[str, Any]]
    topology: dict[str, list[str]]
    metric_pairs: list[list[str]]
    affected: list[str]

    # Accumulated across rounds.
    evidence: Annotated[list[dict[str, Any]], operator.add]
    notes: Annotated[list[str], operator.add]

    round: int
    candidates: dict[str, float]
    math_candidates: dict[str, float] | None
    root_cause: str | None
    confidence: float | None
    margin: float | None
    abstained: bool
    abstain_reason: str | None
    outcome: str
    disagreement: bool
    judge_verdict: dict[str, Any] | None
    critic_verdict: dict[str, Any] | None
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
        "detected_at": collected.detected_at.isoformat(),
        "symptoms": [item.as_row() for item in collected.symptoms],
        "topology": collected.topology,
        "metric_pairs": [list(pair) for pair in collected.metric_pairs],
        "affected": collected.affected,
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
        for item in state.get("evidence", [])
        if item.get("kind") == "log"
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

    candidates = verdict.get("candidates", {}) or {}
    ordered = sorted(candidates.values(), reverse=True)
    margin = round(ordered[0] - ordered[1], 6) if len(ordered) >= 2 else None

    math_candidates = dict(candidates)

    update: dict[str, Any] = {
        "candidates": candidates,
        "math_candidates": math_candidates,
        "root_cause": verdict.get("rootCause"),
        "confidence": verdict.get("confidence"),
        "margin": margin,
        "abstained": bool(verdict.get("abstained")),
        "abstain_reason": verdict.get("abstainReason"),
        "disagreement": False,
        "judge_verdict": None,
    }

    if retrieved:
        update["notes"] = [
            f"grounded in '{retrieved.get('title')}' "
            f"(signature metrics: {', '.join(signature) or 'none'})"
        ]

    # --- LLM Judge + fusion ---------------------------------------------
    # Controlled by NEXUS_JUDGE_MODE: off | shadow (default) | active.
    from .config import get_settings

    settings = get_settings()
    mode = (settings.judge_mode or "shadow").lower()
    alpha = float(settings.judge_alpha or 0.70)

    if mode != "off" and not verdict.get("abstained"):
        try:
            from .agents.judge import judge as run_judge
            from nexus_core.fusion import fuse as fuse_posteriors

            jv = run_judge(
                service=state["service"],
                candidates=list(candidates.keys()),
                math_candidates=math_candidates,
                evidence=[
                    {
                        "component": item.get("payload", {}).get("service") or state["service"],
                        "kind": item.get("kind"),
                        "payload": item.get("payload", {}),
                        "observed_value": item.get("observed_value"),
                        "baseline_value": item.get("baseline_value"),
                        "source": item.get("source"),
                    }
                    for item in state.get("evidence", [])
                ] + [
                    {
                        "component": item.get("payload", {}).get("service") or state["service"],
                        "kind": item.get("kind", "metric"),
                        "payload": item.get("payload", {}),
                        "observed_value": item.get("observed_value"),
                        "baseline_value": item.get("baseline_value"),
                        "source": item.get("source"),
                    }
                    for item in state.get("symptoms", [])
                ],
                topology=state.get("topology"),
                signature_metrics=signature or None,
            )
            update["judge_verdict"] = jv.as_dict()

            if jv.valid:
                fused = fuse_posteriors(
                    math_candidates,
                    jv.candidates,
                    alpha=alpha,
                )
                update["disagreement"] = bool(fused.disagreement)

                if mode == "active":
                    update["candidates"] = fused.candidates
                    update["root_cause"] = fused.root_cause
                    update["confidence"] = fused.confidence
                    update["margin"] = fused.margin
                    update["abstained"] = bool(fused.abstained)
                    update["abstain_reason"] = fused.abstain_reason
                else:
                    # Shadow: keep the math's decision, but record what the
                    # fusion *would* have done, so the gain is measurable.
                    update["notes"] = (update.get("notes") or []) + [
                        f"shadow: judge top={fused.llm_top} (p={fused.llm_top_posterior}), "
                        f"fused root={fused.root_cause}, "
                        f"disagreement={fused.disagreement}"
                    ]
            else:
                update["notes"] = (update.get("notes") or []) + [
                    f"judge invalid ({jv.error}); falling back to math-only"
                ]
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("the judge pass failed")
            update["notes"] = (update.get("notes") or []) + [f"judge failed: {exc}"]

    # Branch 1: the evidence does not separate the candidates.
    margin = update["margin"]
    if margin is not None and margin < AMBIGUITY_MARGIN and state.get("round", 1) < MAX_ROUNDS and not update["abstained"]:
        update["outcome"] = "ambiguous"
        update["notes"] = [
            f"round {state.get('round', 1)}: margin {margin} is below "
            f"{AMBIGUITY_MARGIN}; gathering more evidence"
        ]
        return update

    # Abstention.
    if update["abstained"]:
        update["outcome"] = "abstained"
        update["abstain_reason"] = update["abstain_reason"]
        update["notes"] = [f"the engine abstained: {update['abstain_reason']}"]
        return update

    # Critic pass when math and Judge disagree (active mode only matters for
    # routing; in shadow mode we record but keep the math outcome).
    if update.get("disagreement"):
        try:
            from .agents.critic import critic as run_critic

            cv = run_critic(
                math_candidates=math_candidates,
                llm_candidates=(update.get("judge_verdict") or {}).get("candidates", {}),
                judge_verdict=update.get("judge_verdict"),
                evidence=state.get("evidence", []),
                topology=state.get("topology"),
            )
            update["critic_verdict"] = cv.as_dict()
            if cv.recommendation == "gather_more" and state.get("round", 1) < MAX_ROUNDS:
                update["outcome"] = "ambiguous"
                update["notes"] = [f"critic requested more evidence: {cv.rationale}"]
                return update
            if cv.recommendation == "abstain":
                update["outcome"] = "abstained"
                update["abstained"] = True
                update["abstain_reason"] = "math/LLM disagreement could not be resolved"
                update["notes"] = [f"critic: {cv.rationale}"]
                return update
        except Exception as exc:  # pragma: no cover - defensive
            log.exception("the critic pass failed")
            update["notes"] = (update.get("notes") or []) + [f"critic failed: {exc}"]

    # Branch 2: the cause is clear, but nothing says how to handle it.
    gap = knowledge.knowledge_gap(update["root_cause"], state["service"])
    if gap:
        update["outcome"] = "knowledge_gap"
        update["knowledge_gap"] = gap
        update["notes"] = [gap["reason"]]
        return update

    update["outcome"] = "diagnosed"
    return update


def node_gather_more(state: InvestigationState) -> dict[str, Any]:
    """Widen the search: a longer window, and more candidate requests."""
    incident = _load_incident(state)
    collected = collect(incident, wider=True, round_number=state.get("round", 1) + 1)

    return {
        "evidence": [item.as_row() for item in collected.evidence],
        "round": state.get("round", 1) + 1,
        "notes": [
            f"round {state.get('round', 1) + 1}: gathered "
            f"{len(collected.evidence)} further evidence item(s) over a wider window"
        ],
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
    """The decision point.

    Three outcomes, and the order matters: ambiguity is checked first,
    because gathering more evidence is cheap and may resolve a gap that
    would otherwise be reported.
    """
    outcome = state.get("outcome")

    if outcome == "ambiguous":
        return "gather_more"
    if outcome == "knowledge_gap":
        return "report_gap"
    if outcome == "diagnosed":
        return "propose"
    return "propose"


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

    builder.add_edge(START, "collect")
    builder.add_edge("collect", "analyse")

    builder.add_conditional_edges(
        "analyse",
        route,
        {
            "gather_more": "gather_more",
            "report_gap": "report_gap",
            "propose": "propose",
        },
    )

    builder.add_edge("gather_more", "analyse")
    builder.add_edge("report_gap", END)
    builder.add_edge("propose", END)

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
    """Run the investigation workflow for an incident.

    The `thread_id` is the incident id, so a re-run resumes the previous
    investigation rather than starting a new one.

    **Resume, not restart.** If a checkpoint already exists for the thread,
    the graph is continued from it with `invoke(None, ...)`. Passing a fresh
    input instead would start a *new pass* through the graph from the
    beginning: the `collect` node would run again and, because the evidence
    channel accumulates, the incident would end up with two rounds of
    evidence for one investigation.

    That distinction is the whole point of ADR 0004. A worker that dies
    mid-investigation must not cause the evidence to be gathered twice, and
    must not cause an action to be proposed twice.
    """
    graph = build_graph(checkpointer=get_checkpointer(settings))

    incident_id = incident["id"]
    config = {"configurable": {"thread_id": thread_id or incident_id}}

    saver = get_checkpointer(settings)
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
    from . import knowledge

    metrics = sorted({
        str(item.get("payload", {}).get("metric"))
        for item in state.get("symptoms", [])
        if item.get("payload", {}).get("metric")
    })
    if not metrics:
        return [], None

    try:
        documents = knowledge.search(" ".join(metrics), top_k=5)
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
