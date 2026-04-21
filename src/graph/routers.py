"""
Graph Routers — the traffic controllers of the LangGraph.

What is a router?
    In LangGraph, a router is a plain Python function attached to a
    "conditional edge". After a node finishes, the router inspects
    the state and returns a STRING — the name of the next node to run.

    Unlike agent nodes (which call LLMs and tools), routers are pure
    Python. No LLM calls, no HTTP requests. They just read the state
    and make a decision. This makes them fast, deterministic, and
    easy to test.

How routers connect to the graph:
    In builder.py, routers are wired like this:

        graph.add_conditional_edges(
            "orchestrator_entry",    ← after THIS node finishes...
            orchestrator_router,     ← call THIS function...
            {                        ← and map return values to next nodes:
                "need_clarification": END,
                "start_investigation": "triage",
            },
        )

    The router returns "need_clarification" or "start_investigation",
    and LangGraph routes to the corresponding node (END or "triage").

This file contains two routers:

    1. orchestrator_router
       Runs after: orchestrator_entry_node
       Decides: ask the user a question OR start investigating

    2. quality_gate_router
       Runs after: resolution_agent_node
       Decides: finalize the RCA OR retry specific agents
"""

from __future__ import annotations

from models.state import RCAState
from config import get_settings


# ──────────────────────────────────────────────────────────────
# Router 1: orchestrator_router
# ──────────────────────────────────────────────────────────────
#
# Runs after: orchestrator_entry_node
#
# The orchestrator analyzed the user's query and set one field:
#   state["clarification_needed"] = True or False
#
# This router just reads that field and routes accordingly.
#
# The graph wiring (in builder.py):
#   "need_clarification"  → END    (graph stops, question returned to user)
#   "start_investigation" → triage (investigation begins)
#
# Flow:
#   User: "Voucher DOC100 failed at 4PM"
#     → orchestrator sets clarification_needed = False
#     → router returns "start_investigation"
#     → graph goes to Triage
#
#   User: "Something broke today"
#     → orchestrator sets clarification_needed = True
#     → router returns "need_clarification"
#     → graph ENDs, clarification_question returned to user via API
#     → user responds, graph is re-invoked with the answer
#


def orchestrator_router(state: RCAState) -> str:
    """
    After orchestrator entry: ask the user a question, or start investigating?

    Reads: state["clarification_needed"] (set by orchestrator_entry_node)
    Returns: "need_clarification" or "start_investigation"
    """
    if state.get("clarification_needed", False):
        return "need_clarification"
    return "start_investigation"


# ──────────────────────────────────────────────────────────────
# Router 2: quality_gate_router
# ──────────────────────────────────────────────────────────────
#
# Runs after: resolution_agent_node
#
# This is the most important router — it drives the retry loop.
#
# The Resolution agent evaluated the investigation quality and set:
#   state["quality_evaluation"] = {
#       "score": 0.75,
#       "elk_gaps": ["need upstream service logs"],
#       "code_gaps": [],
#   }
#   state["retry_count"] = 1
#
# This router decides what happens next:
#
#   1. score >= 0.8 → "finalize"
#      Investigation is good enough. Produce the final report.
#
#   2. retry_count >= max_retry_cycles → "finalize"
#      We've retried too many times. Return best-effort report.
#
#   3. score < 0.8 AND retries available → targeted retry
#      Look at which gaps exist to decide WHO retries:
#
#      elk_gaps only  → "retry_elk"
#        Graph: → elk_investigator → codebase_analyst → resolution
#        (ELK searches again with feedback, then cascades through)
#
#      code_gaps only → "retry_code"
#        Graph: → codebase_analyst → resolution
#        (Code analyst searches again, skips ELK)
#
#      both gaps      → "retry_both"
#        Graph: → elk_investigator → codebase_analyst → resolution
#        (Same path as retry_elk — ELK goes first, code follows)
#
#      no gaps        → "finalize"
#        Score is low but Resolution can't say what's missing.
#        Nothing actionable to retry. Return best-effort.
#
# The graph wiring (in builder.py):
#   "finalize"   → finalize_node → END
#   "retry_elk"  → elk_investigator → codebase_analyst → resolution (loop)
#   "retry_code" → codebase_analyst → resolution (loop)
#   "retry_both" → elk_investigator → codebase_analyst → resolution (loop)
#
# Visual:
#   Resolution (score 0.5, elk_gaps)
#       ↓ quality_gate_router → "retry_elk"
#   ELK Investigator (reads retry_feedback, adjusts search)
#       ↓
#   Codebase Analyst (re-analyzes with new ELK data)
#       ↓
#   Resolution (score 0.9, no gaps)
#       ↓ quality_gate_router → "finalize"
#   Finalize → END ✓
#


def quality_gate_router(state: RCAState) -> str:
    """
    After resolution: finalize the report, or retry specific agents?

    Reads:
        state["quality_evaluation"] → {score, elk_gaps, code_gaps}
        state["retry_count"] → how many times we've already retried

    Returns: "finalize" | "retry_elk" | "retry_code" | "retry_both"
    """
    settings = get_settings()
    evaluation = state.get("quality_evaluation") or {}
    retry_count = state.get("retry_count", 0)

    # ── Check 1: Have we exhausted retries? ──
    # Hard cap. No matter how low the score, we stop here.
    # The report will include gaps so the user knows it's partial.
    if retry_count >= settings.max_retry_cycles:
        return "finalize"

    # ── Check 2: Is the score good enough? ──
    score = evaluation.get("score", 0)
    if score >= 0.8:
        return "finalize"

    # ── Check 3: What specifically is missing? ──
    # Only retry if we have actionable gaps to address.
    has_elk_gaps = bool(evaluation.get("elk_gaps"))
    has_code_gaps = bool(evaluation.get("code_gaps"))

    if has_elk_gaps and has_code_gaps:
        # Both agents need to re-investigate.
        # "retry_both" maps to elk_investigator in the graph,
        # which then cascades: ELK → Codebase → Resolution.
        return "retry_both"

    if has_elk_gaps:
        # Only ELK needs more data.
        # ELK re-searches → Codebase re-analyzes → Resolution re-evaluates.
        return "retry_elk"

    if has_code_gaps:
        # Only Codebase Analyst needs more context.
        # Skips ELK entirely → Codebase re-searches → Resolution re-evaluates.
        return "retry_code"

    # ── Check 4: Low score but no actionable gaps ──
    # The Resolution agent said "this isn't great" but couldn't specify
    # what's missing. Nothing useful to retry with. Finalize best-effort.
    return "finalize"