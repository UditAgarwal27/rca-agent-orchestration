"""
API Schemas — Pydantic models for request/response validation.

These models define the shape of data flowing in and out of
the API endpoints (routes.py).

Pydantic does three things for us:
  1. Validates incoming requests (wrong type? missing field? → 422 error)
  2. Serializes outgoing responses to JSON
  3. Generates OpenAPI/Swagger docs automatically (visible at /docs)

Models in this file:

  ChatRequest     → what the user sends to POST /chat
  ChatResponse    → what we send back
  HealthResponse  → what GET /health returns
  RCAReportSchema → the full structured RCA report (nested in ChatResponse)
  EvidenceItem    → a single piece of evidence in the report
  KnownIssueMatch → a match against a past known issue

Who uses this file:
  app/api/routes.py → imports all models for request parsing and response building
"""

from __future__ import annotations

from pydantic import BaseModel, Field


# ──────────────────────────────────────────────────────────────
# Request Models
# ──────────────────────────────────────────────────────────────


class ChatRequest(BaseModel):
    """
    What the user sends to POST /api/v1/chat.

    First message (start new investigation):
        {
            "message": "Voucher DOC100 failed at 4PM today",
            "user_id": "rahul"
        }
        session_id is omitted → routes.py generates a new UUID.

    Follow-up (answer clarification question):
        {
            "message": "It was on the mobile app",
            "session_id": "abc-123-from-previous-response",
            "user_id": "rahul"
        }
        session_id is included → routes.py resumes the graph from checkpoint.
    """

    message: str = Field(
        ...,  # required
        description="The user's message — a question, error description, or answer to a clarification",
        examples=["Voucher DOC100 failed at 4PM today"],
    )

    session_id: str | None = Field(
        default=None,
        description=(
            "Session ID for continuing a conversation. "
            "Omit for first message (a new ID will be generated). "
            "Include the session_id from the previous response to continue."
        ),
        examples=["550e8400-e29b-41d4-a716-446655440000"],
    )

    user_id: str = Field(
        default="anonymous",
        description="User identifier for audit logging",
        examples=["rahul", "ops-team"],
    )


# ──────────────────────────────────────────────────────────────
# Response Models
# ──────────────────────────────────────────────────────────────


class EvidenceItem(BaseModel):
    """
    A single piece of evidence supporting the RCA.

    Types:
      "trace"    → evidence from ELK traces/spans
      "code"     → evidence from source code analysis
      "contract" → evidence from OpenAPI spec validation
      "log"      → evidence from application logs
    """

    type: str = Field(
        ...,
        description="Evidence type: trace, code, contract, or log",
        examples=["trace"],
    )

    detail: str = Field(
        ...,
        description="Human-readable description of the evidence",
        examples=["Trace abc-123 shows voucher-service returned 400 on POST /api/v1/apply"],
    )


class KnownIssueMatch(BaseModel):
    """
    A match against a previously known issue or past RCA.

    Found by the Resolution agent searching pgvector.
    Tells the user: "this has happened before."
    """

    id: str = Field(..., description="ID of the matching past RCA or known issue")
    title: str = Field(..., description="Title of the past incident")
    similarity: float = Field(
        ...,
        description="Cosine similarity score (0.0 to 1.0)",
        ge=0.0,
        le=1.0,
    )


class RCAReportSchema(BaseModel):
    """
    The full structured RCA report.

    Produced by: Resolution agent → Finalize node
    Contains: root cause, evidence, fix suggestion, confidence

    This is what an engineer or business head reads to understand
    what went wrong and how to fix it.
    """

    summary: str = Field(
        default="",
        description=(
            "Human-readable summary of the RCA. "
            "For non-technical users, this is rewritten in plain language "
            "by the finalize node."
        ),
    )

    root_cause: str = Field(
        default="",
        description="Precise one-line technical root cause",
        examples=["booking-orchestrator sends voucherType=LAB for a DOCTOR_BOOKING journey"],
    )

    affected_services: list[str] = Field(
        default_factory=list,
        description="List of services involved in the failure",
        examples=[["voucher-service", "booking-orchestrator"]],
    )

    evidence: list[EvidenceItem] = Field(
        default_factory=list,
        description="Evidence items supporting the root cause",
    )

    suggested_fix: str = Field(
        default="",
        description=(
            "Concrete, actionable fix recommendation. "
            "Names the service, file, and describes the change."
        ),
        examples=[
            "In booking-orchestrator/src/services/voucher.ts, "
            "derive voucherType from journeyContext.type instead of hardcoding 'LAB'"
        ],
    )

    confidence: float = Field(
        default=0.0,
        description="Confidence score from 0.0 (no idea) to 1.0 (certain)",
        ge=0.0,
        le=1.0,
    )

    known_issue_match: KnownIssueMatch | None = Field(
        default=None,
        description="Match against a past RCA or known issue, if found",
    )

    gaps: list[str] = Field(
        default_factory=list,
        description=(
            "Things the investigation couldn't determine. "
            "Present when confidence < 1.0. Helps the user understand "
            "the limits of the analysis."
        ),
        examples=[["Could not find DEBUG-level logs for booking-orchestrator"]],
    )


class ChatResponse(BaseModel):
    """
    What the API returns to the user.

    Two response types:

    type="clarification" — the Orchestrator needs more info:
        {
            "session_id": "abc-123",
            "type": "clarification",
            "message": "Which journey was affected?",
            "report": null,
            "confidence": null
        }

    type="response" — investigation complete, RCA attached:
        {
            "session_id": "abc-123",
            "type": "response",
            "message": "The voucher couldn't be applied because...",
            "report": { ... full RCA report ... },
            "confidence": 0.9
        }
    """

    session_id: str = Field(
        ...,
        description=(
            "Session ID for this conversation. "
            "Send this back in the next request to continue the conversation."
        ),
    )

    type: str = Field(
        default="response",
        description=(
            "Response type: "
            "'clarification' = system needs more info (message is the question), "
            "'response' = investigation complete (message is the summary)"
        ),
        examples=["response", "clarification"],
    )

    message: str = Field(
        ...,
        description=(
            "The main message to show the user. "
            "For type=clarification: the clarification question. "
            "For type=response: the RCA summary."
        ),
    )

    report: dict | None = Field(
        default=None,
        description=(
            "Full structured RCA report (only present for type=response). "
            "Contains: summary, root_cause, affected_services, evidence, "
            "suggested_fix, confidence, known_issue_match, gaps."
        ),
    )

    confidence: float | None = Field(
        default=None,
        description="Confidence score 0.0-1.0 (only present for type=response)",
        ge=0.0,
        le=1.0,
    )


# ──────────────────────────────────────────────────────────────
# Health Check
# ──────────────────────────────────────────────────────────────


class HealthResponse(BaseModel):
    """
    GET /api/v1/health response.

    Used by load balancers, Kubernetes probes, and monitoring.
    Always returns {"status": "ok", "version": "0.1.0"}.
    """

    status: str = Field(default="ok", description="Service status")
    version: str = Field(default="0.1.0", description="API version")