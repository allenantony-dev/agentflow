import json
from collections.abc import AsyncIterable
from typing import Any
from uuid import uuid4

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent

from app.config import settings
from app.logs import setup_logging
from app.schemas import JobRequest, JobStatus
from store import mongo
from store.redis import async_client, events_channel, publish_event
from store.redis import client as redis
from worker.celery_app import app as celery  # the Celery app object only; worker.tasks (agent code) is never imported

setup_logging()
app = FastAPI(title="AgentFlow")

TERMINAL = {"succeeded", "dead", "failed"}


def to_status(doc: dict[str, Any]) -> JobStatus:
    return JobStatus(job_id=doc["_id"], **{k: doc[k] for k in ("status", "steps", "answer", "error")})


def existing_job(job_id: str) -> dict[str, Any]:
    doc = mongo.get_job(job_id)
    if doc is None:
        raise HTTPException(404, "job not found")
    return doc


@app.post("/jobs", status_code=202)
def create_job(req: JobRequest) -> JobStatus:
    job_id = uuid4().hex
    # SET NX GET is one atomic step: it claims the key, or returns the job that already holds it.
    existing = redis.set(f"idem:{req.idempotency_key}", job_id, nx=True, get=True, ex=settings.idempotency_ttl_s)
    if existing is not None:
        doc = mongo.get_job(existing)
        # doc is None only while the first request is between this line and its Mongo insert.
        return to_status(doc) if doc else JobStatus(job_id=existing, status="queued")

    doc = mongo.create_job(job_id, req.query)
    try:
        celery.send_task("run_agent", args=[job_id])
    except Exception as exc:
        # Broker down: free the key so the client can retry with the same idempotency key.
        mongo.update_job(job_id, "failed", error=f"enqueue failed: {exc}")
        redis.delete(f"idem:{req.idempotency_key}")
        raise HTTPException(503, "queue unavailable, retry later") from exc
    return to_status(doc)


@app.get("/jobs/{job_id}")
def get_job(doc: dict[str, Any] = Depends(existing_job)) -> JobStatus:
    return to_status(doc)


@app.get("/dlq")
def dead_letter_queue() -> list[JobStatus]:
    return [to_status(doc) for doc in mongo.dead_jobs()]


@app.post("/jobs/{job_id}/replay", status_code=202)
def replay_job(doc: dict[str, Any] = Depends(existing_job)) -> JobStatus:
    job_id = doc["_id"]
    if not mongo.requeue_dead(job_id):
        raise HTTPException(409, f"only dead jobs can be replayed; this one is {doc['status']}")
    try:
        celery.send_task("run_agent", args=[job_id])
    except Exception as exc:
        mongo.update_job(job_id, "dead", error=f"replay enqueue failed: {exc}")
        raise HTTPException(503, "queue unavailable, retry later") from exc
    publish_event(job_id, {"type": "status", "status": "queued", "error": None})
    # The graph resumes from its checkpoint: nodes that finished before the job died are not run again.
    return to_status(mongo.get_job(job_id) or doc)


@app.get("/jobs/{job_id}/events", response_class=EventSourceResponse, dependencies=[Depends(existing_job)])
async def job_events(job_id: str) -> AsyncIterable[ServerSentEvent]:
    async with async_client.pubsub() as pubsub:
        # Subscribe before reading the current status, so no event can slip between the two.
        await pubsub.subscribe(events_channel(job_id))
        doc = await run_in_threadpool(mongo.get_job, job_id)
        assert doc is not None  # existing_job checked it, and jobs are never deleted
        yield ServerSentEvent(event="status", data={"type": "status", "status": doc["status"], "error": doc["error"]})
        if doc["status"] in TERMINAL:
            return
        async for message in pubsub.listen():
            if message["type"] != "message":
                continue
            event = json.loads(message["data"])
            yield ServerSentEvent(event=event["type"], data=event)
            if event["type"] == "status" and event["status"] in TERMINAL:
                return


def check_rabbitmq() -> None:
    with celery.connection_for_write() as conn:
        conn.ensure_connection(max_retries=1)


def check_postgres() -> None:
    psycopg.connect(settings.postgres_url, connect_timeout=3).close()


@app.get("/health")
def health() -> JSONResponse:
    checks = {
        "redis": redis.ping,
        "mongo": lambda: mongo.jobs().database.client.admin.command("ping"),
        "postgres": check_postgres,
        "rabbitmq": check_rabbitmq,
    }
    results: dict[str, str] = {}
    for name, check in checks.items():
        try:
            check()
            results[name] = "ok"
        except Exception as exc:
            results[name] = f"error: {exc}"
    healthy = all(v == "ok" for v in results.values())
    return JSONResponse(results, status_code=200 if healthy else 503)
