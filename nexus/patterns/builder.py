"""Builder pattern for incident investigation reports."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class IncidentReport:
    incident_id: str | None = None
    service: str | None = None
    severity: str | None = None
    root_cause: str | None = None
    confidence: float | None = None
    candidates: dict[str, float] = field(default_factory=dict)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    remediation: list[str] = field(default_factory=list)
    timeline: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "incident_id": self.incident_id,
            "service": self.service,
            "severity": self.severity,
            "root_cause": self.root_cause,
            "confidence": self.confidence,
            "candidates": self.candidates,
            "evidence": self.evidence,
            "remediation": self.remediation,
            "timeline": self.timeline,
            "metadata": self.metadata,
        }


class IncidentReportBuilder:
    def __init__(self):
        self._report = IncidentReport()

    def with_incident(self, incident_id: str) -> "IncidentReportBuilder":
        self._report.incident_id = incident_id
        return self

    def with_service(self, service: str) -> "IncidentReportBuilder":
        self._report.service = service
        return self

    def with_severity(self, severity: str) -> "IncidentReportBuilder":
        self._report.severity = severity
        return self

    def with_root_cause(self, root_cause: str, confidence: float | None = None) -> "IncidentReportBuilder":
        self._report.root_cause = root_cause
        if confidence is not None:
            self._report.confidence = confidence
        return self

    def with_confidence(self, confidence: float) -> "IncidentReportBuilder":
        self._report.confidence = confidence
        return self

    def with_candidates(self, candidates: dict[str, float]) -> "IncidentReportBuilder":
        self._report.candidates = dict(candidates)
        return self

    def with_evidence(self, evidence: Any) -> "IncidentReportBuilder":
        if isinstance(evidence, list):
            self._report.evidence.extend(evidence)
        else:
            self._report.evidence.append(evidence)
        return self

    def with_remediation(self, action: Any) -> "IncidentReportBuilder":
        if isinstance(action, list):
            self._report.remediation.extend(action)
        else:
            self._report.remediation.append(action)
        return self

    def with_timeline(self, event: Any) -> "IncidentReportBuilder":
        if isinstance(event, list):
            self._report.timeline.extend(event)
        else:
            self._report.timeline.append(event)
        return self

    def with_metadata(self, key: str, value: Any = None) -> "IncidentReportBuilder":
        if isinstance(key, dict):
            self._report.metadata.update(key)
        else:
            self._report.metadata[key] = value
        return self

    def build(self) -> IncidentReport:
        return self._report

    def build_dict(self) -> dict[str, Any]:
        return self._report.to_dict()


__all__ = ["IncidentReport", "IncidentReportBuilder"]
