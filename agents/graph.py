from functools import cache

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from agents.retriever import retriever
from agents.router import router
from agents.state import AgentState
from agents.tools import tool_agent
from agents.writer import writer
from store.postgres import pool


@cache
def get_graph() -> CompiledStateGraph:
    # Checkpoint tables are created once at worker start (worker/celery_app.py).
    graph = StateGraph(AgentState)
    graph.add_node("router", router)
    graph.add_node("retriever", retriever)
    graph.add_node("tool_agent", tool_agent)
    graph.add_node("writer", writer)
    graph.add_edge(START, "router")
    graph.add_conditional_edges(
        "router", lambda state: state["route"], {"retrieve": "retriever", "tool": "tool_agent", "direct": "writer"}
    )
    graph.add_edge("retriever", "writer")
    graph.add_edge("tool_agent", "writer")
    graph.add_edge("writer", END)
    return graph.compile(checkpointer=PostgresSaver(pool()))
