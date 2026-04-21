"""
Graph Builder — wires all agents into a LangGraph state machine.

The graph:
  START → orchestrator_entry
    → (clarification needed?) → END (ask user)
    → (proceed) → triage_agent → elk_investigator → codebase_analyst → resolution
      → (quality gate)
        → finalize (score >= 0.8 or retries exhausted)
        → retry_elk → elk_investigator → codebase_analyst → resolution → ...
        → retry_code → codebase_analyst → resolution → ...
        → retry_both → elk_investigator → codebase_analyst → resolution → ...
  finalize → END
"""

from __future__ import annotations

from langgraph.graph import StateGraph, START, END
# from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from models.state import RCAState
from agents.orchestrator import orchestrator_entry_node, finalize_node
from agents.triage import triage_agent_node
from agents.elk_investigator import elk_investigator_node
from agents.codebase_analyst import codebase_analyst_node
from agents.resolution import resolution_agent_node
from graph.routers import orchestrator_router, quality_gate_router


def build_rca_graph() -> StateGraph:
    """Construct the graph (uncompiled)."""
    graph = StateGraph(RCAState)

    # Nodes
    graph.add_node("orchestrator_entry", orchestrator_entry_node)
    graph.add_node("triage_agent", triage_agent_node)
    graph.add_node("elk_investigator", elk_investigator_node)
    graph.add_node("codebase_analyst", codebase_analyst_node)
    graph.add_node("resolution", resolution_agent_node)
    graph.add_node("finalize", finalize_node)

    # Edges
    graph.add_edge(START, "orchestrator_entry")

    graph.add_conditional_edges(
        "orchestrator_entry", orchestrator_router,
        {"need_clarification": END, "start_investigation": "triage_agent"},
    )

    graph.add_edge("triage_agent", "elk_investigator")
    graph.add_edge("elk_investigator", "codebase_analyst")
    graph.add_edge("codebase_analyst", "resolution")

    graph.add_conditional_edges(
        "resolution", quality_gate_router,
        {
            "retry_elk": "elk_investigator",
            "retry_code": "codebase_analyst",
            "retry_both": "elk_investigator",
            "finalize": "finalize",
        },
    )

    graph.add_edge("finalize", END)
    return graph


# async def compile_graph_with_checkpointer(db_uri: str):
#     """Compile with PostgreSQL checkpointing for conversation persistence."""
#     checkpointer = AsyncPostgresSaver.from_conn_string(db_uri)
#     await checkpointer.setup()
#     graph = build_rca_graph()
#     return graph.compile(checkpointer=checkpointer)


def compile_graph_in_memory():
    """Compile without checkpointing — for testing."""
    return build_rca_graph().compile()