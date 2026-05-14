"""
Orchestrator agent nodes — entry point, ELK feedback, and finalization.

Graph position:
    [orchestrator_entry] → Triage → ELK → Codebase → Resolution → [finalize]
                                      ↘ [elk_feedback] → END (asks user for more info)
"""

from __future__ import annotations

import structlog

from models.state import RCAState
from prompts.orchestrator import ORCHESTRATOR_SYSTEM_PROMPT
from services.llm import llm_call_json, llm_call

logger = structlog.get_logger()


async def orchestrator_entry_node(state: RCAState) -> dict:
    """
    First node in the graph. Analyses the user's query to decide:
      - "investigate" → proceed to triage
      - "clarify"     → ask user for more details (graph ends)
      - "out_of_scope"→ reject non-RCA queries (graph ends)
    """
    trigger = state["trigger"]
    user_query = trigger["raw_query"]
    user_responses = state.get("user_responses", [])

    user_message = f"User query: {user_query}"

    if user_responses:
        user_message += "\n\nThe user also provided these additional details:\n"
        for i, response in enumerate(user_responses, 1):
            user_message += f"  {i}. {response}\n"

    messages = [
        {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]

    parsed = await llm_call_json(messages, model_tier="strong")

    action = parsed.get("action", "investigate")
    needs_clarification = action in ("clarify", "out_of_scope")
    context = parsed.get("context", {})

    logger.info(
        "orchestrator_entry",
        action=action,
        needs_clarification=needs_clarification,
        journey=context.get("journey_type"),
    )


    return {
        "clarification_needed": needs_clarification,
        "clarification_question": parsed.get("message_to_user", ""),
        "investigation_plan": parsed.get("plan", ""),
        "current_phase": "orchestrator",
        "agent_log": [
            {
                "agent": "orchestrator",
                "action": "entry_analysis",
                "result": parsed,
            }
        ],
    }

async def elk_feedback_node(state: RCAState) -> dict:
    """Surfaces ELK's insufficient-data feedback back to the user for more details."""
    feedback = state.get("elk_feedback_to_user", "")
    logger.info("elk_feedback_to_user", feedback=feedback)

    return {
        "clarification_needed": True,
        "clarification_question": feedback,
        "current_phase": "elk_feedback",
        "agent_log": [
            {
                "agent": "orchestrator",
                "action": "elk_feedback",
                "result": {"feedback": feedback},
            }
        ],
    }


async def finalize_node(state: RCAState) -> dict:
    report = state.get("final_report")
    trigger = state.get("trigger", {})

    if not report:
        logger.warning("finalize_no_report")
        return {
            "final_report": {
                "summary": "Investigation could not produce a conclusive RCA.",
                "root_cause": "Unknown",
                "affected_services": [],
                "evidence": [],
                "suggested_fix": "",
                "confidence": 0.0,
                "known_issue_match": None,
                "gaps": ["Insufficient data found during investigation"],
            },
            "current_phase": "finalized",
        }

    user_level = _get_user_technical_level(state)

    if user_level == "non-technical" and report.get("root_cause"):
        logger.info("finalize_rewriting_for_non_technical_user")

        simplified_summary = await llm_call(
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You simplify technical reports for non-technical readers. "
                        "Rewrite the summary so a business head can understand it. "
                        "No jargon. No service names unless necessary. "
                        "Focus on: what went wrong, what's the impact, is it being fixed. "
                        "Keep it under 4 sentences."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"User's original question: {trigger.get('raw_query', '')}\n\n"
                        f"Technical root cause: {report['root_cause']}\n"
                        f"Technical summary: {report.get('summary', '')}\n"
                        f"Suggested fix: {report.get('suggested_fix', '')}\n\n"
                        "Rewrite as a plain-language summary."
                    ),
                },
            ],
            model_tier="medium",
        )
        report["summary"] = simplified_summary

    logger.info("finalize_complete", confidence=report.get("confidence", 0))

    return {
        "final_report": report,
        "current_phase": "finalized",
        "agent_log": [
            {"agent": "orchestrator", "action": "finalized", "result": {}}
        ],
    }


def _get_user_technical_level(state: RCAState) -> str:
    agent_log = state.get("agent_log", [])

    for log in agent_log:
        if log.get("agent") == "orchestrator" and log.get("action") == "entry_analysis":
            return (
                log.get("result", {})
                .get("context", {})
                .get("user_technical_level", "technical")
            )

    return "technical"
