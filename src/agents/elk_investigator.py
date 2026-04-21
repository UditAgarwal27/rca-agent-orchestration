"""
ELK Investigator Agent

This agent's job:
    Given identifiers from the Triage agent (service name, time range,
    maybe a trace ID), dig into Elasticsearch to find what went wrong.

How it works:
    1. We build a prompt telling the LLM what we know so far
    2. We give the LLM 3 tools it can call:
       - elk_search_traces  → find traces matching criteria
       - elk_get_trace_detail → get full span tree for a trace
       - elk_search_logs → search application logs
    3. The agent_executor runs a loop:
       - LLM reads the prompt and decides which tool to call first
       - We execute the tool and return real data to the LLM
       - LLM sees the data, decides if it needs another tool call
       - Eventually LLM has enough info and returns its final analysis
    4. We parse the JSON analysis and write it to the graph state

Example flow:
    LLM: "I'll search for traces in voucher-service around 4PM"
         → calls elk_search_traces(service="voucher-service", time_start=..., time_end=...)

    Tool returns: [{"trace_id": "abc-123", "status_code": 400, ...}, ...]

    LLM: "Found trace abc-123 with a 400 error. Let me get the full span tree."
         → calls elk_get_trace_detail(trace_id="abc-123")

    Tool returns: {"spans": [...], "failed_spans": [{"service": "voucher-service", ...}]}

    LLM: "The failure is in voucher-service. Let me check logs for more context."
         → calls elk_search_logs(service="voucher-service", time_start=..., time_end=..., level="ERROR")

    Tool returns: [{"message": "Invalid voucher type for journey", "error_stack_trace": "..."}]

    LLM: "Now I have enough. Here's my analysis: {final JSON}"
         → loop ends, we return the JSON
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.elk_investigator import ELK_INVESTIGATOR_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
# from tools.registry import ELK_INVESTIGATOR_TOOLS

logger = structlog.get_logger()


async def elk_investigator_node(state: RCAState) -> dict:
    """
    LangGraph node function for the ELK Investigator agent.

    Reads from state:
        - triage: identifiers from the Triage agent
        - retry_feedback: feedback from Resolution if this is a retry
        - elk_findings: previous findings (on retry)

    Writes to state:
        - elk_findings: the investigation results
        - current_phase: "elk_investigation"
        - agent_log: audit trail entry
    """

    # ── Step 1: Gather context from previous agents ──

    triage = state.get("triage", {})

    # ── Step 2: Build the prompt ──
    #
    # We tell the LLM:
    # - What we know from triage (services, time range, etc.)
    # - If this is a retry, what was wrong with the previous attempt
    # - What tools it has available (handled by agent_executor)

    prompt_parts = [
        "Here is what we know from the Triage agent:",
        f"  Journey type: {triage.get('journey', 'unknown')}",
        f"  Services involved: {triage.get('services_involved', [])}",
        f"  Trace ID: {triage.get('trace_id', 'not available')}",
        f"  Time range: {json.dumps(triage.get('time_range', {}))}",
        f"  Search terms: {triage.get('search_terms', [])}",
        f"  Customer ID: {triage.get('customer_id', 'not available')}",
    ]

    # ── Step 2b: Add retry context if this is a re-invocation ──
    #
    # The Resolution agent may have said "your findings were incomplete,
    # I need you to also look at service-B's logs". That feedback
    # comes through retry_feedback in the state.

    retry_feedback = state.get("retry_feedback", [])
    my_feedback = [
        f for f in retry_feedback
        if f.get("target_agent") == "elk_investigator"
    ]

    if my_feedback:
        previous = state.get("elk_findings", {})
        prompt_parts.extend([
            "",
            "╔══════════════════════════════════════════╗",
            "║         THIS IS A RETRY INVOCATION       ║",
            "╚══════════════════════════════════════════╝",
            "",
            f"Feedback from Resolution agent: {my_feedback[-1]['feedback']}",
            "",
            "What you found last time:",
            f"  Trace ID: {previous.get('trace_id', 'none')}",
            f"  Failed spans: {len(previous.get('failed_spans', []))}",
            f"  Gaps you reported: {previous.get('gaps', [])}",
            "",
            "IMPORTANT: Do NOT repeat the same searches.",
            "Try a DIFFERENT strategy based on the feedback above.",
            "Examples: search upstream/downstream services, widen time range,",
            "search logs at DEBUG level, look for a different trace.",
        ])

    prompt_parts.extend([
        "",
        "Use your tools to investigate the error.",
        "When you have enough data, produce your final JSON analysis.",
    ])

    messages = [
        {"role": "system", "content": ELK_INVESTIGATOR_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    # ── Step 3: Run the agent loop ──
    #
    # This is where the magic happens:
    #   agent_executor.run_agent_loop_json(messages, tools)
    #
    # It sends our prompt + tool definitions to the LLM.
    # The LLM decides which tool(s) to call.
    # The executor calls the actual Python functions (elk.py).
    # Results go back to the LLM.
    # Loop continues until LLM gives final JSON.
    #
    # max_iterations=10 means the LLM can make up to 10 tool calls
    # before we force it to stop.

    parsed = await run_agent_loop_json(
        messages=messages,
        # tools=ELK_INVESTIGATOR_TOOLS,
        model_tier="medium",
        max_iterations=10,
    )

    # ── Step 4: Write results to graph state ──

    logger.info(
        "elk_investigator_complete",
        trace_id=parsed.get("trace_id"),
        failed_span_count=len(parsed.get("failed_spans", [])),
        gaps=parsed.get("gaps", []),
    )

    return {
        # Main output — consumed by Codebase Analyst and Resolution agents
        "elk_findings": parsed,

        # Track which phase we're in
        "current_phase": "elk_investigation",

        # Audit trail — appends to agent_log list (uses the `add` reducer)
        "agent_log": [
            {
                "agent": "elk_investigator",
                "action": "trace_analysis",
                "result": {
                    "trace_id": parsed.get("trace_id"),
                    "failed_spans": len(parsed.get("failed_spans", [])),
                    "gaps": parsed.get("gaps", []),
                },
            }
        ],
    }