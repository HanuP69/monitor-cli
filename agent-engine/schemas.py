from typing import Dict, List, Optional, Any
from pydantic import BaseModel, Field

class MetricEvent(BaseModel):
    eventId: str
    timestamp: str
    service: str
    metrics: Dict[str, float] = Field(default_factory=dict)

class AnomalyItem(BaseModel):
    metric: str
    value: float
    baseline: float
    zScore: float
    anomaly: bool

class EvidenceItem(BaseModel):
    group: str
    source: str
    payload: Dict[str, Any]
    confidence_weight: float = 1.0

class BayesianDiagnosis(BaseModel):
    rootCause: str
    confidence: float
    candidates: Dict[str, float]
    method: str = "graph_bayesian_topological_inversion"
    explanation: Optional[str] = None
    recommendedAction: Optional[str] = None
    approvalMode: str = "AUTOMATIC"

class InvestigationState(BaseModel):
    incident_id: str
    service: str
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    edges: List[Dict[str, str]] = Field(default_factory=list)
    topology: Dict[str, List[str]] = Field(default_factory=dict)
    symptoms: List[Dict[str, Any]] = Field(default_factory=list)
    logs: List[str] = Field(default_factory=list)
    metric_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    log_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    dependency_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    historical_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    diagnosis: Optional[BayesianDiagnosis] = None
