from __future__ import annotations
from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    message: str
    session_id: str | None = None
    user_id: str = "anonymous"
    airweave_collection: str


class EvidenceItem(BaseModel):
    type: str
    detail: str


class KnownIssueMatch(BaseModel):
    id: str
    title: str
    similarity: float = Field(..., ge=0.0, le=1.0)


class RCAReportSchema(BaseModel):
    summary: str = ""
    root_cause: str = ""
    affected_services: list[str] = Field(default_factory=list)
    evidence: list[EvidenceItem] = Field(default_factory=list)
    suggested_fix: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    known_issue_match: KnownIssueMatch | None = None
    gaps: list[str] = Field(default_factory=list)


class ChatResponse(BaseModel):
    session_id: str
    type: str = "response"
    message: str
    report: dict | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class DocumentUploadResponse(BaseModel):
    filename: str
    status: str
    entities_count: int = 0
    relationships_count: int = 0
    message: str


class HealthResponse(BaseModel):
    status: str = "ok"
    version: str = "0.1.0"
