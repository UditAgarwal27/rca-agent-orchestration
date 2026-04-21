"""
Resolution Agent — quality gatekeeper and synthesizer.

This is the FIFTH node in the graph (runs after Codebase Analyst).
It's also the most important node because it:
  1. Produces the RCA report that the user will see
  2. Decides whether the investigation was good enough or needs a retry

What it does:
    Takes ALL findings from previous agents (triage, ELK, codebase) and:
      - Searches for similar past RCAs in the knowledge base
      - Searches for known issues/bugs that match
      - Synthesizes everything into a structured RCA report
      - Scores the investigation quality on a 0-1 scale
      - If quality is insufficient, builds targeted feedback for retry

What happens AFTER this node:
    The quality_gate_router (in graph/routers.py) reads the score:

      score >= 0.8 → finalize
        Graph goes to finalize_node, which formats the report for the user.

      score < 0.8 AND retries left → retry
        Graph sends the targeted feedback back to the appropriate agent:
          elk_gaps → retry ELK Investigator
          code_gaps → retry Codebase Analyst
          both → retry both (ELK first, then Codebase, then back to Resolution)

      retries exhausted → finalize anyway
        Return best-effort report with gaps clearly noted.

The retry loop visually:
    ELK → Code → Resolution → (score 0.5, elk_gaps: "need upstream logs")
                      ↓
                  retry_elk
                      ↓
    ELK (retry) → Code → Resolution → (score 0.9, no gaps)
                              ↓
                          finalize ✓

Where it fits in the graph:
    Orchestrator → Triage → ELK → Codebase → [YOU ARE HERE] → Finalize/Retry
"""

from __future__ import annotations

import json
import structlog

from models.state import RCAState
from prompts.resolution import RESOLUTION_SYSTEM_PROMPT
from services.agent_executor import run_agent_loop_json
# from tools.registry import RESOLUTION_TOOLS
from config import get_settings

logger = structlog.get_logger()


async def resolution_agent_node(state: RCAState) -> dict:
    """
    LangGraph node function for the Resolution agent.

    Reads from state:
        trigger          → original user query (for context)
        triage           → resolved identifiers
        elk_findings     → traces, failed spans, errors, payloads
        code_findings    → source code, root cause analysis, contract violations
        retry_count      → how many times we've retried so far
        retry_feedback   → previous feedback (on retry)

    Writes to state:
        final_report         → the RCA draft (consumed by finalize_node)
        quality_evaluation   → score + gaps (consumed by quality_gate_router)
        retry_count          → incremented by 1
        retry_feedback       → targeted feedback for agents (if retry needed)
        current_phase        → "resolution"
        agent_log            → audit trail entry
    """
    settings = get_settings()

    # ── Step 1: Gather ALL context from previous agents ──
    #
    # This is the only agent that reads from every previous agent's output.
    # It needs the full picture to synthesize and evaluate.

    trigger = state["trigger"]
    triage = state.get("triage", {})
    elk_findings = state.get("elk_findings", {})
    code_findings = state.get("code_findings", {})
    retry_count = state.get("retry_count", 0)
    previous_feedback = state.get("retry_feedback", [])

    # ── Step 2: Build the prompt ──
    #
    # We give the LLM EVERYTHING:
    #   - The user's original question (so it can write a relevant summary)
    #   - Triage output (journey, services)
    #   - ELK findings (traces, errors, payloads)
    #   - Code findings (source code, root cause, contract violations)
    #   - Retry context (how many retries, what feedback was given before)
    #
    # The LLM also knows it has two tools (search_past_rcas, search_known_issues)
    # which it should call BEFORE writing the RCA to check for matches.

    prompt_parts = [
        f"Original user query: {trigger['raw_query']}",
        "",
        "───────── TRIAGE ─────────",
        f"Journey: {triage.get('journey')}",
        f"Services: {triage.get('services_involved')}",
        f"Triage reasoning: {triage.get('reasoning', '')}",
    ]

    # ELK findings — the trace-level evidence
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

    # Code findings — the code-level evidence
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

    # Retry context
    prompt_parts.extend([
        "",
        "───────── RETRY STATUS ─────────",
        f"Retry count: {retry_count} / {settings.max_retry_cycles}",
    ])

    if previous_feedback:
        prompt_parts.extend([
            f"Previous feedback given: {json.dumps(previous_feedback, indent=2)}",
            "",
            "Note: you have given feedback before and agents have retried.",
            "Evaluate whether the new findings address your previous concerns.",
        ])

    prompt_parts.extend([
        "",
        "───────── YOUR TASK ─────────",
        "1. Call search_past_rcas to check if a similar error has been investigated before",
        "2. Call search_known_issues to check if this is a known bug",
        "3. Synthesize ALL findings into a coherent RCA report",
        "4. Score the quality using the rubric in your instructions",
        "5. If score < 0.8 and retries remain, specify targeted retry feedback",
        "",
        "Produce your final JSON.",
    ])

    messages = [
        {"role": "system", "content": RESOLUTION_SYSTEM_PROMPT},
        {"role": "user", "content": "\n".join(prompt_parts)},
    ]

    # ── Step 3: Run the LLM ↔ tool loop ──
    #
    # The LLM will typically:
    #
    #   Iteration 1:
    #     LLM → search_past_rcas("voucher type mismatch 400 bad request")
    #          ← pgvector returns: 2 past RCAs, one with 0.87 similarity
    #             "Similar issue found in ticket RCA-042: booking-orchestrator
    #              was sending wrong journeyType. Fixed in PR #1234."
    #
    #   Iteration 2:
    #     LLM → search_known_issues("voucher validation voucherType mismatch")
    #          ← pgvector returns: no matches (this isn't a documented known issue)
    #
    #   Iteration 3:
    #     LLM synthesizes everything → produces final JSON with:
    #       rca_draft: {summary, root_cause, evidence, fix, confidence}
    #       evaluation: {score, has_root_cause, elk_gaps, code_gaps}
    #
    # We use model_tier="strong" because quality evaluation and
    # synthesis require the best reasoning capability.
    # max_iterations=6 is enough — rarely needs more than 2 tool calls
    # plus the final answer.

    parsed = await run_agent_loop_json(
        messages=messages,
        # tools=RESOLUTION_TOOLS,
        model_tier="strong",
        max_iterations=6,
    )

    # ── Step 4: Extract and validate the LLM's output ──
    #
    # The LLM returns two things:
    #   rca_draft: the actual RCA report
    #   evaluation: the quality score + gaps
    #
    # We validate that the score makes sense and that gaps are
    # properly structured for the retry mechanism.

    rca_draft = parsed.get("rca_draft", {})
    evaluation = parsed.get("evaluation", {})
    score = evaluation.get("score", 0)

    # Sanity check: if the LLM says has_root_cause=false but gave score 0.9,
    # something's off. Cap the score based on what's actually present.
    score = _validate_score(score, evaluation, rca_draft)
    evaluation["score"] = score

    logger.info(
        "resolution_complete",
        score=score,
        has_root_cause=evaluation.get("has_root_cause", False),
        has_evidence=evaluation.get("has_evidence", False),
        has_fix=evaluation.get("has_fix_suggestion", False),
        retry_count=retry_count,
        known_issue_match=bool(rca_draft.get("known_issue_match")),
    )

    # ── Step 5: Build the state update ──

    update: dict = {
        # The RCA report — consumed by finalize_node
        "final_report": rca_draft,

        # Quality evaluation — consumed by quality_gate_router
        "quality_evaluation": evaluation,

        # Increment retry count (the quality_gate_router checks this)
        "retry_count": retry_count + 1,

        "current_phase": "resolution",

        "agent_log": [
            {
                "agent": "resolution",
                "action": "evaluation",
                "result": {
                    "score": score,
                    "has_root_cause": evaluation.get("has_root_cause", False),
                    "has_evidence": evaluation.get("has_evidence", False),
                    "has_fix": evaluation.get("has_fix_suggestion", False),
                    "known_issue_match": bool(rca_draft.get("known_issue_match")),
                },
            }
        ],
    }

    # ── Step 6: Build targeted retry feedback (if needed) ──
    #
    # This is the mechanism that drives the retry loop.
    #
    # If the score is below 0.8 and we haven't exhausted retries,
    # we look at elk_gaps and code_gaps from the evaluation.
    #
    # These gaps become retry_feedback entries targeted at specific agents.
    # The quality_gate_router reads these to decide WHERE to retry:
    #   elk_gaps only → retry just ELK Investigator
    #   code_gaps only → retry just Codebase Analyst
    #   both → retry ELK first (cascades to Codebase → Resolution)
    #
    # The targeted agent reads this feedback from state and adjusts
    # its search strategy accordingly.
    #
    # Example:
    #   evaluation.elk_gaps = ["Need logs from booking-orchestrator to see
    #                           what payload it constructed"]
    #   → retry_feedback = [{
    #       "target_agent": "elk_investigator",
    #       "feedback": "Resolution needs... booking-orchestrator logs..."
    #     }]
    #   → quality_gate_router returns "retry_elk"
    #   → graph goes back to elk_investigator_node
    #   → ELK agent reads retry_feedback and searches booking-orchestrator logs
    #   → then cascades: ELK → Codebase → Resolution (re-evaluates)

    if score < 0.8 and retry_count < settings.max_retry_cycles:
        feedback = _build_retry_feedback(evaluation)
        if feedback:
            update["retry_feedback"] = feedback
            logger.info(
                "resolution_requesting_retry",
                targets=[f["target_agent"] for f in feedback],
            )

    return update


def _validate_score(score: float, evaluation: dict, rca_draft: dict) -> float:
    """
    Sanity-check the LLM's quality score.

    The LLM sometimes scores too high or too low relative to what it
    actually found. We cap the score based on hard evidence.

    Rules:
      - No root cause identified → cap at 0.25
      - No evidence (empty failed_spans, no code) → cap at 0.50
      - No fix suggestion → cap at 0.75
      - Has everything → trust the LLM's score
    """
    has_root_cause = evaluation.get("has_root_cause", False)
    has_evidence = evaluation.get("has_evidence", False)
    has_fix = evaluation.get("has_fix_suggestion", False)

    # Also check the rca_draft directly — LLM might say has_root_cause=true
    # but leave root_cause empty
    if not rca_draft.get("root_cause") or rca_draft.get("root_cause") == "Unknown":
        has_root_cause = False
        evaluation["has_root_cause"] = False

    if not rca_draft.get("suggested_fix"):
        has_fix = False
        evaluation["has_fix_suggestion"] = False

    if not rca_draft.get("evidence"):
        has_evidence = False
        evaluation["has_evidence"] = False

    # Apply caps
    if not has_root_cause:
        score = min(score, 0.25)
    elif not has_evidence:
        score = min(score, 0.50)
    elif not has_fix:
        score = min(score, 0.75)

    # Clamp to valid range
    return max(0.0, min(1.0, score))


def _build_retry_feedback(evaluation: dict) -> list[dict]:
    """
    Build targeted retry feedback from the evaluation's gaps.

    Returns a list of feedback dicts, each targeting a specific agent.
    The quality_gate_router uses the target_agent field to decide
    which agent to send back to.
    """
    feedback = []

    elk_gaps = evaluation.get("elk_gaps", [])
    code_gaps = evaluation.get("code_gaps", [])

    if elk_gaps:
        # Flatten gap list into a readable string
        gap_description = "; ".join(elk_gaps) if isinstance(elk_gaps, list) else str(elk_gaps)
        feedback.append({
            "target_agent": "elk_investigator",
            "feedback": (
                f"The Resolution agent determined your ELK findings are insufficient. "
                f"Specifically: {gap_description}. "
                f"Adjust your search strategy to address these gaps."
            ),
        })

    if code_gaps:
        gap_description = "; ".join(code_gaps) if isinstance(code_gaps, list) else str(code_gaps)
        feedback.append({
            "target_agent": "codebase_analyst",
            "feedback": (
                f"The Resolution agent needs more code context. "
                f"Specifically: {gap_description}. "
                f"Search for different services or files to address these gaps."
            ),
        })

    return feedback