"""
Graph builder — assembles the LangGraph state machine for RCA investigations.

Flow:
    START → orchestrator_entry ─┬─ (clarify/out_of_scope) → END
                                └─ (investigate) → triage_agent → elk_investigator
                                        ┌─ (sufficient)     → codebase_analyst → resolution → finalize → END
                                        └─ (need_more_info) → elk_feedback → END
"""

from __future__ import annotations

from langgraph.graph import StateGraph, START, END

from models.state import RCAState
from agents.orchestrator import orchestrator_entry_node, finalize_node, elk_feedback_node
from agents.triage import triage_agent_node
from agents.elk_investigator import elk_investigator_node
from agents.codebase_analyst import codebase_analyst_node
from agents.resolution import resolution_agent_node
from graph.routers import orchestrator_router, elk_feedback_router


def build_rca_graph() -> StateGraph:
    graph = StateGraph(RCAState)

    graph.add_node("orchestrator_entry", orchestrator_entry_node)
    graph.add_node("triage_agent", triage_agent_node)
    graph.add_node("elk_investigator", elk_investigator_node)
    graph.add_node("elk_feedback", elk_feedback_node)
    graph.add_node("codebase_analyst", codebase_analyst_node)
    graph.add_node("resolution", resolution_agent_node)
    graph.add_node("finalize", finalize_node)

    graph.add_edge(START, "orchestrator_entry")

    graph.add_conditional_edges(
        "orchestrator_entry", orchestrator_router,
        {"need_clarification": END, "start_investigation": "triage_agent"},
    )

    graph.add_edge("triage_agent", "elk_investigator")
    graph.add_conditional_edges(
        "elk_investigator", elk_feedback_router,
        {"need_more_info": "elk_feedback", "continue_investigation": "codebase_analyst"},
    )

    graph.add_edge("elk_feedback", END)
    graph.add_edge("codebase_analyst", "resolution")
    graph.add_edge("resolution", "finalize")

    graph.add_edge("finalize", END)
    return graph


def compile_graph_in_memory():
    return build_rca_graph().compile()