import logging
from typing import Any

import httpx
from celery import Task
from celery.exceptions import Reject, SoftTimeLimitExceeded
from langchain_core.exceptions import ModelError
from langchain_core.runnables import RunnableConfig

from agents.graph import get_graph
from app.logs import job_id_var
from store import mongo
from store.tracking import set_status
from worker.celery_app import app

log = logging.getLogger(__name__)


class TransientError(Exception):
    """A failure worth retrying: rate limit, timeout, connection error or 5xx. The only type autoretry_for covers."""


def is_transient(exc: BaseException | None) -> bool:
    while exc is not None:
        if isinstance(exc, ModelError):
            return exc.is_retryable  # LangChain's provider-neutral flag: True for 429, 5xx, timeouts, connection errors
        if isinstance(exc, (httpx.TransportError, SoftTimeLimitExceeded)):  # timeouts and connection errors
            return True
        if isinstance(exc, httpx.HTTPStatusError):
            r = exc.response
            # GitHub reports an exhausted rate limit as 403, not 429.
            return r.status_code == 429 or r.status_code >= 500 or (
                r.status_code == 403 and r.headers.get("x-ratelimit-remaining") == "0"
            )
        exc = exc.__cause__
    return False  # validation errors, 4xx, bugs: retrying cannot help


def run_graph(job_id: str, query: str) -> dict[str, Any]:
    config: RunnableConfig = {"configurable": {"thread_id": job_id}, "recursion_limit": 12}
    graph = get_graph()
    snapshot = graph.get_state(config)
    if snapshot.next:
        log.info("resuming from checkpoint", extra={"next": list(snapshot.next)})
        return graph.invoke(None, config)  # finished nodes are not run again
    if snapshot.values.get("answer"):
        return snapshot.values  # graph finished before a crash; just record the result
    return graph.invoke({"query": query}, config)


@app.task(
    name="run_agent",
    bind=True,
    autoretry_for=(TransientError,),
    retry_backoff=True,  # 1, 2, 4, 8, 16 s ...
    retry_jitter=True,  # ... each randomized, so jobs that failed together don't retry together
    retry_backoff_max=60,
    max_retries=5,
)
def run_agent(self: Task, job_id: str) -> None:
    token = job_id_var.set(job_id)
    try:
        job = mongo.get_job(job_id)
        if job is None or job["status"] in ("succeeded", "dead"):
            log.info("skipping job", extra={"status": job and job["status"]})
            return  # finished already (crash between the Mongo write and the ack), or dead (only replay revives it)

        attempt = self.request.retries + 1
        set_status(job_id, "running")
        log.info("job started", extra={"attempt": attempt})
        try:
            state = run_graph(job_id, job["query"])
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"
            if is_transient(exc) and self.request.retries < self.max_retries:
                log.warning("transient failure, retrying", extra={"attempt": attempt, "error": error})
                set_status(job_id, "queued", error=error)
                raise TransientError(error) from exc
            # Out of retries, or a poison message that no retry can fix: park it for a human.
            log.error("job dead", extra={"attempt": attempt, "error": error, "transient": is_transient(exc)})
            set_status(job_id, "dead", error=error)
            raise Reject(error, requeue=False) from exc  # with acks_late, RabbitMQ dead-letters it to agent.dead
        set_status(job_id, "succeeded", answer=state["answer"], error=None)
        log.info("job succeeded", extra={"attempt": attempt})
    finally:
        job_id_var.reset(token)
