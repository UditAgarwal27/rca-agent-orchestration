from __future__ import annotations

from typing import Annotated, Literal
from operator import add
from pydantic import BaseModel, Field


# ──────────────────────────────────────────────
# Sub-models used inside graph state
# ──────────────────────────────────────────────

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


class QualityEvaluation(BaseModel):
    score: float = 0.0
    has_root_cause: bool = False
    has_evidence: bool = False
    has_fix_suggestion: bool = False
    elk_gaps: list[str] = Field(default_factory=list)
    code_gaps: list[str] = Field(default_factory=list)
    reasoning: str = ""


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


class RetryFeedback(BaseModel):
    target_agent: str
    feedback: str


# ──────────────────────────────────────────────
# Main LangGraph State
# ──────────────────────────────────────────────
# LangGraph uses TypedDict for state, not Pydantic.
# We keep Pydantic models above for validation,
# and serialize to dicts when updating state.

from typing import TypedDict


class RCAState(TypedDict):
    # Input
    trigger: dict  # InvestigationTrigger

    # Orchestrator
    investigation_plan: str
    clarification_needed: bool
    clarification_question: str
    user_responses: Annotated[list[str], add]

    # Triage
    triage: dict | None  # TriageOutput

    # Investigation
    elk_findings: dict | None  # ELKFindings
    code_findings: dict | None  # CodeFindings

    # Quality loop
    quality_evaluation: dict | None  # QualityEvaluation
    retry_count: int
    retry_feedback: Annotated[list[dict], add]  # RetryFeedback entries

    # Output
    final_report: dict | None  # RCAReport

    # Meta
    current_phase: str
    agent_log: Annotated[list[dict], add]  # AgentLogEntry entries