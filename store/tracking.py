import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from langchain_core.runnables import RunnableConfig

from app.logs import job_id_var, node_var
from app.schemas import Status
from store import mongo
from store.redis import publish_event

log = logging.getLogger(__name__)
Node = Callable[[Any], Any]


def set_status(job_id: str, status: Status, **fields: Any) -> None:
    mongo.update_job(job_id, status, **fields)
    publish_event(job_id, {"type": "status", "status": status, "error": fields.get("error")})


def tracked(name: str) -> Callable[[Node], Callable[[Any, RunnableConfig], Any]]:
    """Record every run of a graph node: a step on the job in Mongo, a log line and a live event."""

    def decorate(node: Node) -> Callable[[Any, RunnableConfig], Any]:
        # No functools.wraps on purpose: LangGraph passes `config` only to functions whose signature has it,
        # and wraps would make the signature look like the inner node's (state only).
        def run(state: Any, config: RunnableConfig) -> Any:
            job_id = config["configurable"]["thread_id"]
            # Set here, inside the node, so the LLM cache key and log lines are right wherever LangGraph runs it.
            tokens = job_id_var.set(job_id), node_var.set(name)
            publish_event(job_id, {"type": "node", "node": name, "status": "started"})
            started = datetime.now(UTC)
            status, error = "ok", None
            try:
                return node(state)
            except Exception as exc:
                status, error = "error", f"{type(exc).__name__}: {exc}"
                raise
            finally:
                ended = datetime.now(UTC)
                duration_ms = int((ended - started).total_seconds() * 1000)
                mongo.push_step(job_id, {
                    "node": name,
                    "started_at": started,
                    "ended_at": ended,
                    "duration_ms": duration_ms,
                    "status": status,
                    "error": error,
                })
                publish_event(job_id, {"type": "node", "node": name, "status": status, "duration_ms": duration_ms, "error": error})
                log.info("node finished", extra={"status": status, "duration_ms": duration_ms, "error": error})
                node_var.reset(tokens[1])
                job_id_var.reset(tokens[0])

        return run

    return decorate
