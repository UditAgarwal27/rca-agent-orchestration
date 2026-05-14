"""
Codebase Analyst agent — searches source code for root cause context.

Graph position: Orchestrator → Triage → ELK → [YOU ARE HERE] → Resolution
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.codebase_analyst import CODEBASE_ANALYST_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
from tools.airweave import search_codebase

logger = structlog.get_logger()


# ──────────────────────────────────────────────
# Tool schemas (OpenAI function-calling format)
# ──────────────────────────────────────────────

CODEBASE_TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "search_codebase",
            "description": (
                "Search the codebase via Airweave for files, API contracts, and code relevant to the error. "
                "Returns matching code snippets with file paths and scores."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search query (e.g. 'voucher redemption error handling')"},
                    "max_results": {"type": "integer", "description": "Max results to return (default 10)"},
                },
                "required": ["query"],
            },
        },
    },
]


async def codebase_analyst_node(state: RCAState) -> dict:
    """
    Searches the codebase for files and API contracts relevant to the
    error identified by triage and ELK, then produces a root-cause analysis.
    """
    triage = state.get("triage") or {}
    elk_findings = state.get("elk_findings") or {}
    airweave_collection = state.get("airweave_collection")

    # Build tool handlers with collection context
    async def _search_codebase(query: str, max_results: int = 10) -> list[dict]:
        return await search_codebase(query=query, max_results=max_results, collection=airweave_collection)

    tool_handlers = {
        "search_codebase": _search_codebase,
    }

    # ── Build prompt from triage + ELK context ──
    prompt_parts = [
        "Triage data:",
        f"  Journey: {triage.get('journey')}",
        f"  Services involved: {triage.get('services_involved')}",
        "",
        "ELK Findings (from the previous agent):",
    ]

    failed_spans = elk_findings.get("failed_spans", [])
    if failed_spans:
        prompt_parts.append(f"  Failed spans: {json.dumps(failed_spans, indent=2)}")
    else:
        prompt_parts.append("  Failed spans: none found")

    error_msgs = elk_findings.get("error_messages", [])
    if error_msgs:
        prompt_parts.append(f"  Error messages: {error_msgs}")

    payloads = elk_findings.get("request_payloads", {})
    if payloads:
        prompt_parts.append(f"  Request payloads: {json.dumps(payloads, indent=2)}")
    else:
        prompt_parts.append("  Request payloads: not captured in ELK")

    prompt_parts.extend([
        f"  ELK agent's reasoning: {elk_findings.get('reasoning', 'none')}",
        f"  ELK agent's suggested next steps: {elk_findings.get('suggested_next_steps', [])}",
    ])


    prompt_parts.extend([
        "",
        "Use your tools to find the relevant code and API contracts.",
        "Then produce your final JSON analysis.",
    ])

    messages = [
        {"role": "system", "content": CODEBASE_ANALYST_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    parsed = await run_agent_loop_json(
        messages=messages,
        model_tier="strong",
        max_iterations=10,
        tool_schemas=CODEBASE_TOOL_SCHEMAS,
        tool_handlers=tool_handlers,
    )

    logger.info(
        "codebase_analyst_complete",
        files_found=len(parsed.get("relevant_files", [])),
        has_fix=bool(parsed.get("suggested_fix")),
        gaps=parsed.get("gaps", []),
    )

    return {
        "code_findings": parsed,
        "current_phase": "code_analysis",
        "agent_log": [
            {
                "agent": "codebase_analyst",
                "action": "code_analysis",
                "result": {
                    "files_found": len(parsed.get("relevant_files", [])),
                    "has_fix": bool(parsed.get("suggested_fix")),
                    "gaps": parsed.get("gaps", []),
                },
            }
        ],
    }

