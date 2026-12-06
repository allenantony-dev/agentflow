from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Status = Literal["queued", "running", "succeeded", "failed", "dead"]


class JobRequest(BaseModel):
    query: str = Field(min_length=3, max_length=2000)
    idempotency_key: str = Field(min_length=1, max_length=200)


class Step(BaseModel):
    node: str
    started_at: datetime
    ended_at: datetime
    duration_ms: int
    status: Literal["ok", "error"]
    error: str | None = None


class JobStatus(BaseModel):
    job_id: str
    status: Status
    steps: list[Step] = []
    answer: str | None = None
    error: str | None = None
