"""
Triage Agent — Translates business language into technical identifiers.

This is the SECOND node in the graph (runs after Orchestrator).

What it does:
    The user said something like "voucher DOC100 failed at 4PM".
    The Orchestrator decided we have enough to investigate.
    Now Triage needs to figure out:
      - Which journey? → voucher_application
      - Which services? → [voucher-service, pricing-engine, ...]
      - What time window? → 15:30 to 16:30 today
      - What to search for? → ["DOC100"]
      - Trace ID? → null (user didn't give one)

    The ELK Investigator (next node) will use these identifiers
    to search Elasticsearch for the actual error.

How it does it:
    Unlike the Orchestrator (which has no tools), Triage HAS a tool:
    `search_journey_flows` — searches flow.md files via Airweave to
    find which microservices are involved in a journey.

    This means Triage uses the agent_executor loop:
      1. We send the prompt + tool definition to the LLM
      2. LLM decides: "I should search for voucher application journey"
      3. LLM responds with a tool_call for search_journey_flows
      4. agent_executor runs the actual Python function (calls Airweave API)
      5. Airweave returns flow.md content showing the service chain
      6. agent_executor sends that result back to the LLM
      7. LLM now knows the services, produces its final JSON output
      8. Loop ends, we return the JSON

Where it fits in the graph:
    Orchestrator → [YOU ARE HERE: Triage] → ELK Investigator → ...
"""

from __future__ import annotations

from datetime import datetime, timezone

import structlog

from models.state import RCAState
from prompts.triage import TRIAGE_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
# from tools.registry import TRIAGE_TOOLS

logger = structlog.get_logger()


async def triage_agent_node(state: RCAState) -> dict:
    """
    LangGraph node function for the Triage agent.

    Reads from state:
        trigger.raw_query    → the user's original message
        investigation_plan   → the plan from Orchestrator
        user_responses       → any clarification answers
        agent_log            → orchestrator's identified_context

    Writes to state:
        triage          → the resolved identifiers (journey, services, time, etc.)
        current_phase   → "triage"
        agent_log       → audit trail entry (appends)
    """

    # ── Step 1: Gather context from state ──
    #
    # We need three things:
    #   - The user's raw query (what they typed)
    #   - The orchestrator's plan (what it decided to investigate)
    #   - The orchestrator's identified_context (journey type, time hints, etc.)
    #
    # The identified_context is buried in agent_log because that's where
    # the orchestrator stored its analysis.

    trigger = state["trigger"]
    raw_query = trigger["raw_query"]
    plan = state.get("investigation_plan", "")
    user_responses = state.get("user_responses", [])

    # Pull the orchestrator's context extraction from agent_log
    orchestrator_context = _get_orchestrator_context(state)

    # ── Step 2: Build the prompt ──
    #
    # We give the LLM:
    #   - The system prompt (its role + instructions)
    #   - The user message with all context
    #   - Today's date (so it can resolve "today", "yesterday", etc.)
    #
    # The LLM also receives tool definitions (handled by agent_executor),
    # so it knows it CAN call search_journey_flows.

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
            f"  Time hint: {orchestrator_context.get('time_hint', 'none')}",
            f"  Identifiers: {orchestrator_context.get('identifiers', [])}",
        ])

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
        "Search for the journey flow using your tool, then produce your final JSON.",
    ])

    messages = [
        {"role": "system", "content": TRIAGE_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(user_message_parts)},
    ]

    # ── Step 3: Run the agent loop ──
    #
    # This is where Triage differs from the Orchestrator.
    # Orchestrator used llm_call_json() (one-shot, no tools).
    # Triage uses run_agent_loop_json() (loop with tools).
    #
    # What happens inside:
    #
    #   Iteration 1:
    #     LLM sees the prompt + knows about search_journey_flows tool
    #     LLM responds: "I want to call search_journey_flows('voucher application journey')"
    #     agent_executor calls the actual Python function in tools/airweave.py
    #     Airweave returns: [{"content": "## Voucher Flow\n1. voucher-service ...", ...}]
    #     agent_executor appends this result to the conversation
    #
    #   Iteration 2:
    #     LLM sees the original prompt + tool result
    #     LLM now knows the service chain from flow.md
    #     LLM responds with final JSON: {"journey": "voucher_application", "services_involved": [...], ...}
    #     No more tool calls → loop ends
    #
    # max_iterations=5 is plenty — Triage rarely needs more than 1-2 tool calls.

    parsed = await run_agent_loop_json(
        messages=messages,
        # tools=TRIAGE_TOOLS,
        model_tier="medium",
        max_iterations=5,
    )

    # ── Step 4: Write results to state ──
    #
    # The `triage` field in state will be read by:
    #   - ELK Investigator: uses services_involved, time_range, search_terms, trace_id
    #   - Codebase Analyst: uses services_involved, journey
    #   - Resolution Agent: uses everything for cross-referencing

    logger.info(
        "triage_complete",
        journey=parsed.get("journey"),
        services=parsed.get("services_involved"),
        trace_id=parsed.get("trace_id"),
        confidence=parsed.get("confidence"),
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
    """
    Helper: pull the orchestrator's identified_context from agent_log.

    The orchestrator stored its analysis like:
    {
        "agent": "orchestrator",
        "action": "entry_analysis",
        "result": {
            "identified_context": {
                "journey_type": "voucher_application",
                "time_hint": "4PM today",
                "identifiers": ["DOC100"]
            }
        }
    }

    We extract that identified_context here so we don't repeat work.
    """
    agent_log = state.get("agent_log", [])

    for log in agent_log:
        if log.get("agent") == "orchestrator" and log.get("action") == "entry_analysis":
            return log.get("result", {}).get("identified_context", {})

    return {}