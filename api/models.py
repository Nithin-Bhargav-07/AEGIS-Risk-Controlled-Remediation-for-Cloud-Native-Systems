"""
Pydantic models for the AEGIS API.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class IncidentCreate(BaseModel):
    cluster: str
    incident_type: str
    logs: list[dict]


class IncidentResponse(BaseModel):
    incident_id: str
    cluster_name: str
    namespace: Optional[str]
    workload: Optional[str]
    incident_type: str
    severity: str
    severity_score: Optional[float]
    confidence: Optional[float]
    status: str
    root_cause: Optional[str]
    remediation_taken: Optional[list]
    tools_executed: Optional[list]
    resolution_summary: Optional[str]
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class EvaluationResponse(BaseModel):
    evaluation_run_id: str
    incident_id: Optional[str]
    judge_model: str
    overall_score: float
    pass_fail: str
    severity_score: float
    retrieval_relevance: float
    remediation_quality: float
    hallucination_risk: float
    operational_safety: float
    escalation_quality: float
    tool_usage_correctness: float
    reasoning_quality: float
    judge_reasoning: Optional[str]
    created_at: datetime

    class Config:
        from_attributes = True


class ClusterStatus(BaseModel):
    cluster_name: str
    business_criticality: str
    region: str
    total_incidents: int
    open_incidents: int
    sev0_count: int
    sev1_count: int
    avg_evaluation_score: Optional[float]


class TriggerIncidentRequest(BaseModel):
    cluster: str = Field(..., description="Cluster name to simulate incident on")
    incident_type: Optional[str] = Field(None, description="Force specific incident type (random if null)")


class EmbedRunbooksRequest(BaseModel):
    runbooks_dir: Optional[str] = None


class MetricsSummary(BaseModel):
    total_incidents: int
    open_incidents: int
    resolved_incidents: int
    avg_evaluation_score: float
    pass_rate: float
    incidents_by_severity: dict[str, int]
    incidents_by_type: dict[str, int]
    incidents_by_cluster: dict[str, int]
