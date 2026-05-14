"""
Graph routing functions.

Each router inspects the current state and returns a string key
that maps to the next node via add_conditional_edges().
"""

from __future__ import annotations

from models.state import RCAState


def orchestrator_router(state: RCAState) -> str:
    """After orchestrator: investigate or ask the user for clarification."""
    if state.get("clarification_needed", False):
        return "need_clarification"
    return "start_investigation"


def elk_feedback_router(state: RCAState) -> str:
    """After ELK: continue if sufficient, otherwise ask the user for more info."""
    elk_sufficient = state.get("elk_sufficient", False)

    if not elk_sufficient:
        return "need_more_info"
    return "continue_investigation"
