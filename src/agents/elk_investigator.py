"""
ELK Investigator agent — searches Elasticsearch for traces, logs, and errors.

Graph position: Orchestrator → Triage → [YOU ARE HERE] → Codebase Analyst
                                              ↘ elk_feedback → END (if insufficient data)
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.elk_investigator import ELK_INVESTIGATOR_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
from tools.elk import elk_search_traces, elk_get_trace_detail

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Tool schemas (OpenAI function-calling format)
# ──────────────────────────────────────────────

ELK_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "elk_search_traces",
            "description": (
                "Search Elasticsearch for failed transactions for a given service and time range. "
                "Only accepts: service, time_start, time_end, trace_id, max_results. No other parameters."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "service": {"type": "string", "description": "Service name (e.g. 'voucherrx')"},
                    "time_start": {"type": "string", "description": "ISO 8601 start time"},
                    "time_end": {"type": "string", "description": "ISO 8601 end time"},
                    "trace_id": {"type": "string", "description": "Optional trace ID to filter by"},
                    "max_results": {"type": "integer", "description": "Max results to return (default 20)"},
                },
                "required": ["service", "time_start", "time_end"],
                "additionalProperties": False,
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "elk_get_trace_detail",
            "description": (
                "Fetch the complete distributed trace for a specific trace ID. "
                "Returns all spans sorted chronologically with failed spans highlighted."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "trace_id": {"type": "string", "description": "The trace ID to fetch"},
                    "max_spans": {"type": "integer", "description": "Max spans to return (default 100)"},
                },
                "required": ["trace_id"],
            },
        },
    },
    # {
    #     "type": "function",
    #     "function": {
    #         "name": "elk_search_logs",
    #         "description": (
    #             "Search application logs for a specific service and time range. "
    #             "Useful for stack traces, debug context, and error details not in traces."
    #         ),
    #         "parameters": {
    #             "type": "object",
    #             "properties": {
    #                 "service": {"type": "string", "description": "Service name (e.g. 'voucher-service')"},
    #                 "time_start": {"type": "string", "description": "ISO 8601 start time"},
    #                 "time_end": {"type": "string", "description": "ISO 8601 end time"},
    #                 "level": {"type": "string", "enum": ["ERROR", "WARN", "INFO", "DEBUG"], "description": "Minimum log level (default ERROR)"},
    #                 "query": {"type": "string", "description": "Free-text filter on log messages"},
    #                 "max_results": {"type": "integer", "description": "Max log entries to return (default 50)"},
    #             },
    #             "required": ["service", "time_start", "time_end"],
    #         },
    #     },
    # },
]

ELK_TOOL_HANDLERS = {
    "elk_search_traces": elk_search_traces,
    "elk_get_trace_detail": elk_get_trace_detail,
    # "elk_search_logs": elk_search_logs,
}


# ──────────────────────────────────────────────
# Node function
# ──────────────────────────────────────────────

async def elk_investigator_node(state: RCAState) -> dict:
    """
    Queries ELK (Elasticsearch) for traces, failed spans, error logs,
    and request payloads. Sets elk_sufficient=False if nothing useful
    is found, triggering a feedback loop to ask the user for more details.
    """
    triage = state.get("triage") or {}

    prompt_parts = [
        "Here is what we know from the Triage agent:",
        f"  Journey type: {triage.get('journey', 'unknown')}",
        f"  Services involved: {triage.get('services_involved', [])}",
        f"  Trace ID: {triage.get('trace_id', 'not available')}",
        f"  Time range: {json.dumps(triage.get('time_range', {}))}",
        f"  Search terms: {triage.get('search_terms', [])}",
        f"  Customer ID: {triage.get('customer_id', 'not available')}",
        "",
        "IMPORTANT: You may call each tool AT MOST ONCE. Do not repeat any tool call.",
        "After your tool calls return, immediately produce your final JSON analysis.",
    ]

    messages = [
        {"role": "system", "content": ELK_INVESTIGATOR_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    parsed = await run_agent_loop_json(
        messages=messages,
        tool_schemas=ELK_TOOL_SCHEMAS,
        tool_handlers=ELK_TOOL_HANDLERS,
        model_tier="medium",
        max_iterations=2,
    )

    # ── ELK sufficiency is determined by the LLM ──
    elk_sufficient = parsed.get("elk_sufficient", False)
    elk_feedback = parsed.get("elk_feedback", "")

    if not elk_sufficient and not elk_feedback:
        elk_feedback = (
            "ELK investigation could not find relevant data with the current details. "
            "Please provide more details such as a trace ID, service name, or Kubernetes container name."
        )

    logger.info(
        "elk_investigator_complete",
        trace_id=parsed.get("trace_id"),
        failed_span_count=len(parsed.get("failed_spans", [])),
        gaps=parsed.get("gaps", []),
        elk_sufficient=elk_sufficient,
    )

    return {
        "elk_findings": parsed,
        "elk_sufficient": elk_sufficient,
        "elk_feedback_to_user": elk_feedback,
        "current_phase": "elk_investigation",
        "agent_log": [
            {
                "agent": "elk_investigator",
                "action": "trace_analysis",
                "result": {
                    "trace_id": parsed.get("trace_id"),
                    "failed_spans": len(parsed.get("failed_spans", [])),
                    "gaps": parsed.get("gaps", []),
                    "elk_sufficient": elk_sufficient,
                },
            }
        ],
    }