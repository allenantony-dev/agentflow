from typing import Any
from uuid import uuid4

import psycopg
from celery import Celery
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from app.config import settings
from app.schemas import JobRequest, JobStatus
from store import mongo
from store.redis import client as redis

app = FastAPI(title="AgentFlow")

# The API only publishes messages by task name. It never imports the agent code, so it cannot call the LLM.
broker = Celery(broker=settings.rabbitmq_url)
broker.conf.task_default_queue = "agent"


def to_status(doc: dict[str, Any]) -> JobStatus:
    return JobStatus(job_id=doc["_id"], **{k: doc[k] for k in ("status", "steps", "answer", "error")})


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
        broker.send_task("run_agent", args=[job_id])
    except Exception as exc:
        # Broker down: free the key so the client can retry with the same idempotency key.
        mongo.update_job(job_id, "failed", error=f"enqueue failed: {exc}")
        redis.delete(f"idem:{req.idempotency_key}")
        raise HTTPException(503, "queue unavailable, retry later") from exc
    return to_status(doc)


@app.get("/jobs/{job_id}")
def get_job(job_id: str) -> JobStatus:
    doc = mongo.get_job(job_id)
    if doc is None:
        raise HTTPException(404, "job not found")
    return to_status(doc)


def check_rabbitmq() -> None:
    with broker.connection_for_write() as conn:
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
