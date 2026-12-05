from functools import cache

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from agents.router import router
from agents.state import AgentState
from agents.writer import writer
from app.config import settings


@cache
def get_graph() -> CompiledStateGraph:
    # Built lazily in each worker process: a Postgres connection must not cross a fork.
    # Checkpoint tables are created once at worker start (worker/celery_app.py).
    pool = ConnectionPool(
        settings.postgres_url,
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )
    graph = StateGraph(AgentState)
    graph.add_node("router", router)
    graph.add_node("writer", writer)
    graph.add_edge(START, "router")
    graph.add_edge("router", "writer")  # Phase 1: every route goes to the writer
    graph.add_edge("writer", END)
    return graph.compile(checkpointer=PostgresSaver(pool))
