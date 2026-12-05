from typing import Any, Literal

from pydantic import BaseModel, Field

Status = Literal["queued", "running", "succeeded", "failed", "dead"]


class JobRequest(BaseModel):
    query: str = Field(min_length=3, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class JobStatus(BaseModel):
    job_id: str
    status: Status
    steps: list[dict[str, Any]] = []
    answer: str | None = None
    error: str | None = None
