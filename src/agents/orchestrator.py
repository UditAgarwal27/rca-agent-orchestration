"""
Orchestrator Agent — The Brain of the RCA system.

This file contains TWO LangGraph node functions:

1. orchestrator_entry_node (FIRST node in the graph)
   - Reads the user's query
   - Decides: ask for clarification OR start investigating
   - Extracts context: journey type, time, identifiers, user level

2. finalize_node (LAST node in the graph)
   - Takes the RCA report produced by the Resolution agent
   - If user is non-technical, rewrites the summary in plain language
   - Returns the final report

Neither of these nodes use tools. They just make LLM calls
for reasoning and text generation.
"""

from __future__ import annotations

import structlog

from models.state import RCAState
from prompts.orchestrator import ORCHESTRATOR_SYSTEM_PROMPT
from services.llm import llm_call_json, llm_call

logger = structlog.get_logger()


# ──────────────────────────────────────────────────────────────
# Node 1: orchestrator_entry_node
# ──────────────────────────────────────────────────────────────
#
# This is a LangGraph "node function". Here's how it works:
#
#   - LangGraph calls this function and passes in `state`
#   - `state` is a dict containing ALL the data flowing through the graph
#   - We read what we need from state (the user's query)
#   - We do our work (call the LLM)
#   - We return a PARTIAL dict with only the fields we want to update
#   - LangGraph merges our return value into the state
#
# After this node runs, the graph checks the `orchestrator_router`
# function (in graph/routers.py) to decide what happens next:
#   - If clarification_needed == True  → graph ENDs, question goes to user
#   - If clarification_needed == False → graph goes to Triage node
#


async def orchestrator_entry_node(state: RCAState) -> dict:
    """
    First node in the graph. Analyzes the user's query.

    Reads from state:
        trigger.raw_query  → the user's message
        user_responses     → any previous answers to clarification questions

    Writes to state:
        clarification_needed   → True/False
        clarification_question → the question to ask (if needed)
        investigation_plan     → what to investigate (if proceeding)
        current_phase          → "orchestrator"
        agent_log              → audit trail entry
    """

    # ── Step 1: Read input from state ──
    #
    # The `trigger` was set by investigation.py when the user sent their message.
    # It contains raw_query, source ("chat" or "proactive_scan"), session_id, user_id.
    #
    # `user_responses` contains answers to any clarification questions we asked before.
    # On the first run this is empty. If we asked "which journey?" and the user replied,
    # that reply is here.

    trigger = state["trigger"]
    user_query = trigger["raw_query"]
    user_responses = state.get("user_responses", [])

    # ── Step 2: Build the LLM messages ──
    #
    # We send two messages to the LLM:
    #   1. system prompt → tells the LLM its role and how to respond
    #   2. user message  → the actual query + any prior responses
    #
    # The LLM will analyze the query and respond with JSON telling us
    # whether to proceed or ask for clarification.

    user_message = f"User query: {user_query}"

    # If user previously answered a clarification question, include that
    if user_responses:
        user_message += f"\n\nThe user also provided these additional details:\n"
        for i, response in enumerate(user_responses, 1):
            user_message += f"  {i}. {response}\n"

    messages = [
        {"role": "system", "content": ORCHESTRATOR_SYSTEM_PROMPT},
        {"role": "user", "content": user_message},
    ]

    # ── Step 3: Call the LLM ──
    #
    # llm_call_json() sends the messages to the LLM via LiteLLM,
    # asks for JSON output, and parses the response.
    #
    # We use "strong" model tier because this is user-facing —
    # we need good intent understanding and natural language.
    #
    # No tools needed here. The orchestrator just thinks.

    parsed = await llm_call_json(messages, model_tier="strong")

    # ── Step 4: Return state updates ──
    #
    # We return a dict. LangGraph merges this into the shared state.
    # We ONLY return the fields we want to change.
    #
    # After this, the graph calls `orchestrator_router` (in routers.py)
    # which checks `clarification_needed`:
    #   True  → graph goes to END (returns question to user)
    #   False → graph goes to "triage" node

    needs_clarification = parsed.get("needs_clarification", False)

    logger.info(
        "orchestrator_entry",
        needs_clarification=needs_clarification,
        journey=parsed.get("identified_context", {}).get("journey_type"),
    )

    print(parsed)

    return {
        "clarification_needed": needs_clarification,
        "clarification_question": parsed.get("question", ""),
        "investigation_plan": parsed.get("plan", ""),
        "current_phase": "orchestrator",

        # agent_log uses the `add` reducer (defined in state.py),
        # so this list APPENDS to existing logs instead of overwriting.
        "agent_log": [
            {
                "agent": "orchestrator",
                "action": "entry_analysis",
                "result": parsed,
            }
        ],
    }


# ──────────────────────────────────────────────────────────────
# Node 2: finalize_node
# ──────────────────────────────────────────────────────────────
#
# This is the LAST node in the graph. It runs after the Resolution
# agent has produced an RCA report.
#
# Its job:
#   - Check if we even have a report (investigation might have failed)
#   - Check if the user is non-technical (from orchestrator's earlier analysis)
#   - If non-technical → rewrite the summary in plain language
#   - Return the final report
#


async def finalize_node(state: RCAState) -> dict:
    """
    Last node. Formats the final RCA report for the user.

    Reads from state:
        final_report → the RCA draft from the Resolution agent
        agent_log    → to find the user's technical level
        trigger      → the original query (for context in rewriting)

    Writes to state:
        final_report → the finalized report (possibly rewritten)
        current_phase → "finalized"
    """

    report = state.get("final_report")
    trigger = state.get("trigger", {})

    # ── Handle case where investigation produced nothing ──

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

    # ── Check user's technical level ──
    #
    # Back in orchestrator_entry_node, the LLM identified the user's
    # technical level and stored it in agent_log. We dig it out here.
    #
    # If the user is non-technical (e.g., a Business Head), we rewrite
    # the summary to remove jargon.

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
    """
    Helper: extract the user's technical level from the orchestrator's
    earlier analysis stored in agent_log.
    """
    agent_log = state.get("agent_log", [])

    for log in agent_log:
        if log.get("agent") == "orchestrator" and log.get("action") == "entry_analysis":
            return (
                log.get("result", {})
                .get("identified_context", {})
                .get("user_technical_level", "technical")
            )

    return "technical"  # default: assume technical