from __future__ import annotations

from typing import Annotated, Literal
from operator import add
from pydantic import BaseModel, Field


class InvestigationTrigger(BaseModel):
    raw_query: str
    source: Literal["chat", "proactive_scan"] = "chat"
    session_id: str = ""
    user_id: str = ""


class TriageOutput(BaseModel):
    journey: str | None = None
    services_involved: list[str] = Field(default_factory=list)
    trace_id: str | None = None
    time_range: dict = Field(default_factory=dict)
    search_terms: list[str] = Field(default_factory=list)
    customer_id: str | None = None
    confidence: float = 0.0
    reasoning: str = ""


class ELKFindings(BaseModel):
    trace_id: str = ""
    span_tree: list[dict] = Field(default_factory=list)
    failed_spans: list[dict] = Field(default_factory=list)
    error_messages: list[str] = Field(default_factory=list)
    request_payloads: dict = Field(default_factory=dict)
    timeline: list[dict] = Field(default_factory=list)
    reasoning: str = ""
    gaps: list[str] = Field(default_factory=list)
    suggested_next_steps: list[str] = Field(default_factory=list)


class CodeFindings(BaseModel):
    relevant_files: list[dict] = Field(default_factory=list)
    root_cause_analysis: str = ""
    suggested_fix: str | None = None
    contract_violations: list[dict] = Field(default_factory=list)
    reasoning: str = ""
    gaps: list[str] = Field(default_factory=list)
    suggested_next_steps: list[str] = Field(default_factory=list)


class RCAReport(BaseModel):
    summary: str = ""
    root_cause: str = ""
    affected_services: list[str] = Field(default_factory=list)
    evidence: list[dict] = Field(default_factory=list)
    suggested_fix: str = ""
    confidence: float = 0.0
    known_issue_match: dict | None = None
    gaps: list[str] = Field(default_factory=list)


class AgentLogEntry(BaseModel):
    agent: str
    action: str
    result: dict = Field(default_factory=dict)


from typing import TypedDict


class RCAState(TypedDict):
    trigger: dict
    investigation_plan: str
    clarification_needed: bool
    clarification_question: str
    user_responses: Annotated[list[str], add]
    triage: dict | None
    elk_findings: dict | None
    elk_sufficient: bool
    elk_feedback_to_user: str
    code_findings: dict | None
    final_report: dict | None
    current_phase: str
    agent_log: Annotated[list[dict], add]
    airweave_collection: str | None
