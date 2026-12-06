from datetime import UTC, datetime
from functools import cache
from typing import Any

from pymongo import MongoClient
from pymongo.collection import Collection

from app.config import settings
from app.schemas import Status


@cache
def jobs() -> Collection[dict[str, Any]]:
    # Created lazily: MongoClient is not fork-safe, and Celery forks its pool after importing this module.
    # Timeouts on every call: a stalled Mongo raises (and the job retries) instead of hanging the worker.
    client: MongoClient[dict[str, Any]] = MongoClient(
        settings.mongo_url, serverSelectionTimeoutMS=3000, connectTimeoutMS=3000, socketTimeoutMS=5000
    )
    return client[settings.mongo_db]["jobs"]


def create_job(job_id: str, query: str) -> dict[str, Any]:
    doc = {
        "_id": job_id,
        "query": query,
        "status": "queued",
        "steps": [],
        "answer": None,
        "error": None,
        "created_at": datetime.now(UTC),
    }
    jobs().insert_one(doc)
    return doc


def get_job(job_id: str) -> dict[str, Any] | None:
    return jobs().find_one({"_id": job_id})


def update_job(job_id: str, status: Status, **fields: Any) -> None:
    jobs().update_one({"_id": job_id}, {"$set": {"status": status, **fields}})


def push_step(job_id: str, step: dict[str, Any]) -> None:
    jobs().update_one({"_id": job_id}, {"$push": {"steps": step}})


def requeue_dead(job_id: str) -> bool:
    """Atomically move a dead job back to queued. Only one of two concurrent replays can win."""
    result = jobs().update_one({"_id": job_id, "status": "dead"}, {"$set": {"status": "queued", "error": None}})
    return result.modified_count == 1


def dead_jobs(limit: int = 100) -> list[dict[str, Any]]:
    return list(jobs().find({"status": "dead"}).sort("created_at", -1).limit(limit))
