import os
import asyncio
import httpx
from fastapi import FastAPI
from pydantic import BaseModel
from typing import List, Dict, Any, Optional

from schemas import InvestigationState
from graph import build_investigation_graph
from rag import KnowledgeRAG

app = FastAPI(title="NEXUS Agent Engine")
rag_engine = KnowledgeRAG()
investigation_graph = build_investigation_graph()

class TriageRequest(BaseModel):
    incident_id: str
    service: str
    nodes: List[Dict[str, Any]] = []
    edges: List[Dict[str, str]] = []
    topology: Dict[str, List[str]] = {}
    symptoms: List[Dict[str, Any]] = []
    logs: List[str] = []

@app.on_event("startup")
def on_startup():
    knowledge_path = os.path.join(os.path.dirname(__file__), "..", "knowledge")
    if os.path.exists(knowledge_path):
        try:
            rag_engine.index_directory(knowledge_path)
        except:
            pass

@app.get("/health")
def health_check():
    return {"status": "UP", "engine": "FastAPI + LangGraph + Bayesian"}

@app.post("/triage")
def triage_incident(req: TriageRequest):
    query_text = f"{req.service} " + " ".join([str(s.get("metric", "")) for s in req.symptoms]) + " " + " ".join(req.logs)
    historical_matches = []
    try:
        historical_matches = rag_engine.search(query_text, top_k=3)
    except:
        pass

    active_topology = dict(req.topology)
    for edge in req.edges:
        src = edge.get("from") or edge.get("source")
        dst = edge.get("to") or edge.get("target")
        if src and dst:
            if src not in active_topology:
                active_topology[src] = []
            if dst not in active_topology[src]:
                active_topology[src].append(dst)

    state_input = InvestigationState(
        incident_id=req.incident_id,
        service=req.service,
        nodes=req.nodes,
        edges=req.edges,
        topology=active_topology,
        symptoms=req.symptoms,
        logs=req.logs,
        historical_evidence=historical_matches
    )

    final_state = investigation_graph.invoke(state_input)
    return {
        "success": True,
        "incident_id": req.incident_id,
        "diagnosis": final_state.get("diagnosis"),
        "metric_evidence": final_state.get("metric_evidence"),
        "log_evidence": final_state.get("log_evidence"),
        "dependency_evidence": final_state.get("dependency_evidence"),
        "historical_evidence": historical_matches
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
