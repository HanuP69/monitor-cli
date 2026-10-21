from typing import Dict, Any
from langgraph.graph import StateGraph, END
from schemas import InvestigationState
from agents import MetricAgent, LogAgent, DependencyAgent, SupervisorAgent

metric_agent = MetricAgent()
log_agent = LogAgent()
dep_agent = DependencyAgent()
supervisor = SupervisorAgent()

def collect_symptoms(state: InvestigationState) -> Dict[str, Any]:
    return {"incident_id": state.incident_id, "service": state.service}

def run_metric_agent(state: InvestigationState) -> Dict[str, Any]:
    current_metrics = {}
    for sym in state.symptoms:
        if "metric" in sym and "value" in sym:
            current_metrics[sym["metric"]] = sym["value"]

    evidence = metric_agent.analyze(current_metrics)
    return {"metric_evidence": evidence}

def run_log_agent(state: InvestigationState) -> Dict[str, Any]:
    logs = list(state.logs)
    for s in state.symptoms:
        if "detail" in s and s["detail"]:
            logs.append(s["detail"])
    evidence = log_agent.analyze(logs)
    return {"log_evidence": evidence}

def run_dep_agent(state: InvestigationState) -> Dict[str, Any]:
    evidence = dep_agent.analyze(state.service, state.topology)
    return {"dependency_evidence": evidence}

def run_synthesis(state: InvestigationState) -> Dict[str, Any]:
    logs = [l.get("raw", "") for l in state.log_evidence if "raw" in l]
    if not logs:
        logs = list(state.logs)
        for s in state.symptoms:
            if "detail" in s and s["detail"]:
                logs.append(s["detail"])

    node_names = []
    node_meta = {}
    for item in state.nodes:
        if isinstance(item, dict) and "id" in item:
            node_names.append(item["id"])
            node_meta[item["id"]] = item
        elif isinstance(item, str):
            node_names.append(item)

    diag = supervisor.synthesize(
        service=state.service,
        anomalies=state.metric_evidence or state.symptoms,
        logs=logs,
        historical_matches=state.historical_evidence,
        topology=state.topology,
        nodes=node_names if node_names else None,
        node_metadata=node_meta
    )

    return {"diagnosis": diag}

def build_investigation_graph():
    builder = StateGraph(InvestigationState)

    builder.add_node("collect", collect_symptoms)
    builder.add_node("metric_agent", run_metric_agent)
    builder.add_node("log_agent", run_log_agent)
    builder.add_node("dep_agent", run_dep_agent)
    builder.add_node("synthesize", run_synthesis)

    builder.set_entry_point("collect")
    builder.add_edge("collect", "metric_agent")
    builder.add_edge("metric_agent", "log_agent")
    builder.add_edge("log_agent", "dep_agent")
    builder.add_edge("dep_agent", "synthesize")
    builder.add_edge("synthesize", END)

    return builder.compile()
