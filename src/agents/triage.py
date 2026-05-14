"""
Triage agent — enriches the query with journey context and extracts
structured identifiers for downstream agents (ELK, Codebase).

Graph position: Orchestrator → [YOU ARE HERE] → ELK Investigator
"""

from __future__ import annotations

from datetime import datetime, timezone

import structlog

from models.state import RCAState
from prompts.triage import TRIAGE_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
from services.neo4j import fetch_journey_context

logger = structlog.get_logger()


async def triage_agent_node(state: RCAState) -> dict:
    """
    Resolves identifiers, time ranges, and services from the user query.
    Enriches with Neo4j journey context when a known journey is detected.
    """

    trigger = state["trigger"]
    raw_query = trigger["raw_query"]
    plan = state.get("investigation_plan", "")
    user_responses = state.get("user_responses", [])

    # Pull the orchestrator's context extraction from agent_log
    orchestrator_context = _get_orchestrator_context(state)

    # ── Step 1b: Enrich with Neo4j journey context ──
    journey_type = orchestrator_context.get("journey_type", "unknown") if orchestrator_context else "unknown"
    neo4j_context = await fetch_journey_context(journey_type)

    if neo4j_context:
        logger.info(
            "triage_neo4j_context_fetched",
            journey_name=neo4j_context.get("journey_name"),
            services_count=len(neo4j_context.get("services", [])),
        )

    # ── Step 2: Build the prompt ──

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    user_message_parts = [
        f"Today's date: {today}",
        "",
        f"User's original query: {raw_query}",
        "",
        f"Orchestrator's investigation plan: {plan}",
    ]

    # Add orchestrator's extracted context if available
    if orchestrator_context:
        user_message_parts.extend([
            "",
            "Orchestrator already extracted:",
            f"  Journey type: {orchestrator_context.get('journey_type', 'unknown')}",
            f"  Identifiers: {orchestrator_context.get('identifiers', [])}",
            f"  Time window: {orchestrator_context.get('time_window', {})}",
            f"  Error signals: {orchestrator_context.get('error_signals', [])}",
        ])

    # Add Neo4j journey context — services involved
    if neo4j_context:
        user_message_parts.extend([
            "",
            "═══ Knowledge Graph Context (from Neo4j) ═══",
            f"  Matched journey: {neo4j_context.get('journey_name', 'N/A')}",
            f"  Description: {neo4j_context.get('journey_description', 'N/A')}",
        ])
        if neo4j_context.get("services"):
            user_message_parts.append(f"  Services involved: {', '.join(neo4j_context['services'])}")
        user_message_parts.append("═══════════════════════════════════════════")

    # Add any additional user responses
    if user_responses:
        user_message_parts.extend([
            "",
            "Additional details from user:",
        ])
        for i, resp in enumerate(user_responses, 1):
            user_message_parts.append(f"  {i}. {resp}")

    user_message_parts.extend([
        "",
        "Analyze the above context and produce your final JSON with resolved identifiers.",
    ])

    messages = [
        {"role": "system", "content": TRIAGE_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(user_message_parts)},
    ]

    # ── Step 3: Run the agent loop ──

    parsed = await run_agent_loop_json(
        messages=messages,
        tool_schemas=None,
        tool_handlers=None,
        model_tier="medium",
        max_iterations=5,
    )

    logger.info(
        "triage_complete",
        journey=parsed.get("journey"),
        services=parsed.get("services_involved"),
        trace_id=parsed.get("trace_id"),
        confidence=parsed.get("confidence"),
        result=parsed,
    )


    return {
        "triage": parsed,
        "current_phase": "triage",
        "agent_log": [
            {
                "agent": "triage",
                "action": "resolved_identifiers",
                "result": parsed,
            }
        ],
    }


def _get_orchestrator_context(state: RCAState) -> dict:
    agent_log = state.get("agent_log", [])

    for log in agent_log:
        if log.get("agent") == "orchestrator" and log.get("action") == "entry_analysis":
            return log.get("result", {}).get("context", {})

    return {}

