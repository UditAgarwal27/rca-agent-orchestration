"""
Resolution Agent — synthesizer and report generator.

This is the FIFTH node in the graph (runs after Codebase Analyst).
It takes ALL findings from previous agents (triage, ELK, codebase) and:
  - Searches for similar past RCAs in the knowledge base
  - Searches for known issues/bugs that match
  - Synthesizes everything into a structured RCA report

Where it fits in the graph:
    Orchestrator → Triage → ELK → Codebase → [YOU ARE HERE] → Finalize
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.resolution import RESOLUTION_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json

logger = structlog.get_logger()


async def resolution_agent_node(state: RCAState) -> dict:
    """
    LangGraph node function for the Resolution agent.

    Reads from state:
        trigger          → original user query (for context)
        triage           → resolved identifiers
        elk_findings     → traces, failed spans, errors, payloads
        code_findings    → source code, root cause analysis, contract violations

    Writes to state:
        final_report         → the RCA draft (consumed by finalize_node)
        current_phase        → "resolution"
        agent_log            → audit trail entry
    """

    # ── Step 1: Gather ALL context from previous agents ──
    trigger = state["trigger"]
    triage = state.get("triage") or {}
    elk_findings = state.get("elk_findings") or {}
    code_findings = state.get("code_findings") or {}

    # ── Step 2: Build the prompt ──
    prompt_parts = [
        f"Original user query: {trigger['raw_query']}",
        "",
        "───────── TRIAGE ─────────",
        f"Journey: {triage.get('journey')}",
        f"Services: {triage.get('services_involved')}",
        f"Triage reasoning: {triage.get('reasoning', '')}",
    ]

    prompt_parts.extend([
        "",
        "───────── ELK FINDINGS ─────────",
        f"Trace ID: {elk_findings.get('trace_id', 'none')}",
        f"Failed spans: {json.dumps(elk_findings.get('failed_spans', []), indent=2)}",
        f"Error messages: {elk_findings.get('error_messages', [])}",
        f"Request payloads: {json.dumps(elk_findings.get('request_payloads', {}), indent=2)}",
        f"ELK reasoning: {elk_findings.get('reasoning', '')}",
        f"ELK gaps: {elk_findings.get('gaps', [])}",
    ])

    prompt_parts.extend([
        "",
        "───────── CODE FINDINGS ─────────",
        f"Relevant files: {json.dumps(code_findings.get('relevant_files', []), indent=2)}",
        f"Root cause analysis: {code_findings.get('root_cause_analysis', 'none')}",
        f"Suggested fix: {code_findings.get('suggested_fix', 'none')}",
        f"Contract violations: {json.dumps(code_findings.get('contract_violations', []), indent=2)}",
        f"Code reasoning: {code_findings.get('reasoning', '')}",
        f"Code gaps: {code_findings.get('gaps', [])}",
    ])

    prompt_parts.extend([
        "",
        "───────── YOUR TASK ─────────",
        "Synthesize ALL findings into a coherent RCA report.",
        "",
        "Produce your final JSON.",
    ])

    messages = [
        {"role": "system", "content": RESOLUTION_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    # ── Step 3: Run the LLM ↔ tool loop ──
    parsed = await run_agent_loop_json(
        messages=messages,
        model_tier="strong",
        max_iterations=6,
    )

    # ── Step 4: Extract the RCA report ──
    rca_draft = parsed.get("rca_draft", {})

    logger.info(
        "resolution_complete",
        has_root_cause=bool(rca_draft.get("root_cause")),
        has_evidence=bool(rca_draft.get("evidence")),
        has_fix=bool(rca_draft.get("suggested_fix")),
        known_issue_match=bool(rca_draft.get("known_issue_match")),
    )

    return {
        "final_report": rca_draft,
        "current_phase": "resolution",
        "agent_log": [
            {
                "agent": "resolution",
                "action": "evaluation",
                "result": {
                    "has_root_cause": bool(rca_draft.get("root_cause")),
                    "has_evidence": bool(rca_draft.get("evidence")),
                    "has_fix": bool(rca_draft.get("suggested_fix")),
                    "known_issue_match": bool(rca_draft.get("known_issue_match")),
                },
            }
        ],
    }
