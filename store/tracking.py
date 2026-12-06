from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.runnables import RunnableConfig

from store import mongo

Node = Callable[[Any], Any]


def tracked(name: str) -> Callable[[Node], Callable[[Any, RunnableConfig], Any]]:
    """Record every run of a graph node as a step on its job: timing, status and error."""

    def decorate(node: Node) -> Callable[[Any, RunnableConfig], Any]:
        # No functools.wraps on purpose: LangGraph passes `config` only to functions whose signature has it,
        # and wraps would make the signature look like the inner node's (state only).
        def run(state: Any, config: RunnableConfig) -> Any:
            job_id = config["configurable"]["thread_id"]
            started = datetime.now(UTC)
            status, error = "ok", None
            try:
                return node(state)
            except Exception as exc:
                status, error = "error", f"{type(exc).__name__}: {exc}"
                raise
            finally:
                ended = datetime.now(UTC)
                mongo.push_step(job_id, {
                    "node": name,
                    "started_at": started,
                    "ended_at": ended,
                    "duration_ms": int((ended - started).total_seconds() * 1000),
                    "status": status,
                    "error": error,
                })

        return run

    return decorate
