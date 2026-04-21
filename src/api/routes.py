"""
API Routes — FastAPI endpoints for the RCA-AGENT.

This file defines the HTTP endpoints that the chat UI calls.
There are only two endpoints:

    GET  /api/v1/health  → is the service alive?
    POST /api/v1/chat    → send a message, get back an RCA or a question

How the chat flow works:

    ┌─────────┐          ┌──────────┐          ┌──────────────────┐
    │  User   │──POST───▶│ /chat    │──────────▶│ run_investigation│
    │  (UI)   │          │          │          │ (LangGraph)      │
    │         │◀─────────│          │◀─────────│                  │
    └─────────┘          └──────────┘          └──────────────────┘

    Step 1: User sends first message (no session_id)
      → routes.py calls run_investigation()
      → LangGraph runs: Orchestrator → Triage → ELK → Code → Resolution → Finalize
      → returns ChatResponse with session_id + RCA report

    Step 2 (if clarification needed): User sends follow-up (WITH session_id)
      → routes.py calls continue_investigation()
      → LangGraph resumes from checkpoint with user's answer
      → returns ChatResponse with the RCA report

    The session_id is the key to conversation continuity.
    It maps to a LangGraph checkpoint in PostgreSQL.
    Same session_id = same investigation, resumed from where it left off.

Where this file fits:

    main.py creates the FastAPI app and includes this router:
        app.include_router(router, prefix="/api/v1")

    So the full URL becomes:
        POST https://your-server:8000/api/v1/chat
        GET  https://your-server:8000/api/v1/health
"""

from __future__ import annotations

import uuid

import structlog
from fastapi import APIRouter, HTTPException

from models.schemas import ChatRequest, ChatResponse, HealthResponse
from services.investigation import run_investigation, continue_investigation

logger = structlog.get_logger()

router = APIRouter()


# ──────────────────────────────────────────────────────────────
# GET /health
# ──────────────────────────────────────────────────────────────
#
# Simple health check. Used by:
#   - Load balancers to know if the service is alive
#   - Docker/Kubernetes health probes
#   - Monitoring dashboards
#
# Returns 200 with {"status": "ok", "version": "0.1.0"}
#


@router.get("/health", response_model=HealthResponse)
async def health():
    """Health check endpoint."""
    return HealthResponse()


# ──────────────────────────────────────────────────────────────
# POST /chat
# ──────────────────────────────────────────────────────────────
#
# The main endpoint. Accepts a user message and returns one of:
#
#   1. type="clarification"
#      The Orchestrator needs more info before investigating.
#      message = the clarification question
#      report = null
#
#      Example response:
#      {
#          "session_id": "abc-123",
#          "type": "clarification",
#          "message": "Which journey was affected — voucher, doctor, or lab booking?",
#          "report": null,
#          "confidence": null
#      }
#
#   2. type="response"
#      Investigation complete. RCA report attached.
#      message = human-readable summary
#      report = full structured RCA
#      confidence = 0.0 to 1.0
#
#      Example response:
#      {
#          "session_id": "abc-123",
#          "type": "response",
#          "message": "The voucher couldn't be applied because...",
#          "report": {
#              "summary": "...",
#              "root_cause": "...",
#              "affected_services": ["voucher-service", "booking-orchestrator"],
#              "evidence": [...],
#              "suggested_fix": "...",
#              "confidence": 0.9,
#              "known_issue_match": null,
#              "gaps": []
#          },
#          "confidence": 0.9
#      }
#
# Request body (ChatRequest):
#   {
#       "message": "Voucher DOC100 failed at 4PM",
#       "session_id": null,          ← null for first message, set for follow-ups
#       "user_id": "rahul"           ← optional, defaults to "anonymous"
#   }
#


@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest):
    """
    Main chat endpoint for RCA investigations.

    First message:  send WITHOUT session_id → starts new investigation.
    Follow-up:      send WITH session_id → resumes from checkpoint.
    """
    session_id = request.session_id or str(uuid.uuid4())

    logger.info(
        "chat_request",
        session_id=session_id,
        is_continuation=bool(request.session_id),
        user_id=request.user_id,
        message_preview=request.message[:100],
    )

    try:
        if request.session_id:
            # ── Follow-up message ──
            #
            # The user previously received a clarification question
            # and is now answering it. We resume the graph from the
            # PostgreSQL checkpoint using the same session_id (thread_id).
            #
            # continue_investigation() calls graph.aupdate_state() to
            # inject the user's response, then graph.ainvoke(None) to
            # resume execution from where it paused.

            result = await continue_investigation(
                session_id=session_id,
                user_response=request.message,
            )
        else:
            # ── New investigation ──
            #
            # First message from the user. We create a fresh graph state
            # and run the full pipeline:
            #   Orchestrator → Triage → ELK → Code → Resolution → Finalize
            #
            # The session_id becomes the LangGraph thread_id for checkpointing.
            # If the Orchestrator decides it needs clarification, the graph
            # pauses at END and returns the question. The user's next message
            # comes in as a follow-up (above) with the same session_id.
            result = await run_investigation(
                raw_query=request.message,
                session_id=session_id,
                user_id=request.user_id,
            )

        # ── Build response ──

        if result.get("clarification_needed"):
            # Orchestrator decided it needs more info.
            # Return the question to the user. They'll respond with
            # a follow-up message using the same session_id.
            logger.info("chat_clarification", session_id=session_id)

            return ChatResponse(
                session_id=session_id,
                type="clarification",
                message=result.get(
                    "clarification_question",
                    "Could you provide more details about the issue?",
                ),
            )

        # Investigation complete — return the RCA report.
        report = result.get("final_report", {})

        logger.info(
            "chat_response",
            session_id=session_id,
            confidence=report.get("confidence"),
            affected_services=report.get("affected_services"),
        )

        return ChatResponse(
            session_id=session_id,
            type="response",
            message=report.get("summary", "Investigation complete."),
            report=report,
            confidence=report.get("confidence"),
        )

    except Exception as e:
        # Catch any unexpected errors and return a clean error response
        # instead of a raw 500 stack trace.
        logger.error("chat_error", session_id=session_id, error=str(e))
        raise HTTPException(
            status_code=500,
            detail=f"Investigation failed: {str(e)}",
        )