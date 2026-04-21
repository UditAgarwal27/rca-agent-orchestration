"""
Core investigation runner — the single entry point that both
the chat API (Phase 1) and the scheduler (Phase 2) will call.
"""

from __future__ import annotations

import uuid
import structlog

from models.state import RCAState, InvestigationTrigger

logger = structlog.get_logger()

# The compiled graph is set at app startup
_compiled_graph = None


def set_compiled_graph(graph):
    global _compiled_graph
    _compiled_graph = graph


def get_compiled_graph():
    if _compiled_graph is None:
        raise RuntimeError("Graph not initialized. Call set_compiled_graph() first.")
    return _compiled_graph


async def run_investigation(
    raw_query: str,
    session_id: str | None = None,
    user_id: str = "anonymous",
    source: str = "chat",
    user_responses: list[str] | None = None,
) -> dict:
    """
    Run a full RCA investigation.

    Returns the final state dict containing:
    - final_report (if investigation completed)
    - clarification_needed + clarification_question (if more info needed)
    - agent_log (audit trail)
    """
    graph = get_compiled_graph()

    if session_id is None:
        session_id = str(uuid.uuid4())

    trigger = InvestigationTrigger(
        raw_query=raw_query,
        source=source,
        session_id=session_id,
        user_id=user_id,
    )

    initial_state: RCAState = {
        "trigger": {"raw_query": raw_query, "source": source, "session_id": session_id, "user_id": user_id},
        "investigation_plan": "",
        "clarification_needed": False,
        "clarification_question": "",
        "user_responses": user_responses or [],
        "triage": None,
        "elk_findings": None,
        "code_findings": None,
        "quality_evaluation": None,
        "retry_count": 0,
        "retry_feedback": [],
        "final_report": None,
        "current_phase": "init",
        "agent_log": [],
    }

    config = {"configurable": {"thread_id": session_id}}

    logger.info("run_investigation", session_id=session_id, query=raw_query[:100])

    result = await graph.ainvoke(initial_state, config)

    logger.info(
        "investigation_complete",
        session_id=session_id,
        phase=result.get("current_phase"),
        confidence=result.get("final_report", {}).get("confidence")
        if result.get("final_report")
        else None,
    )

    return result


async def continue_investigation(
    session_id: str,
    user_response: str,
) -> dict:
    """
    Continue an investigation after user provides clarification.
    Resumes the graph from the checkpointed state.
    """
    graph = get_compiled_graph()
    config = {"configurable": {"thread_id": session_id}}

    # Update state with user's response and clear clarification flag
    await graph.aupdate_state(
        config,
        {
            "user_responses": [user_response],
            "clarification_needed": False,
        },
    )

    logger.info("continue_investigation", session_id=session_id)

    result = await graph.ainvoke(None, config)
    return result