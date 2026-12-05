from typing import Any

from langchain_core.runnables import RunnableConfig

from agents.graph import get_graph
from store import mongo
from worker.celery_app import app


@app.task(name="run_agent")
def run_agent(job_id: str) -> None:
    job = mongo.get_job(job_id)
    if job is None or job["status"] == "succeeded":
        return  # redelivered after it already finished (crash between the Mongo write and the ack)

    mongo.update_job(job_id, "running")
    config: RunnableConfig = {"configurable": {"thread_id": job_id}, "recursion_limit": 12}
    try:
        graph = get_graph()
        snapshot = graph.get_state(config)
        if snapshot.next:
            state: dict[str, Any] = graph.invoke(None, config)  # resume from the last completed node
        elif snapshot.values.get("answer"):
            state = snapshot.values  # graph finished before a crash; just record the result
        else:
            state = graph.invoke({"query": job["query"]}, config)
    except Exception as exc:
        mongo.update_job(job_id, "failed", error=f"{type(exc).__name__}: {exc}")
        raise
    mongo.update_job(job_id, "succeeded", answer=state["answer"], error=None)
