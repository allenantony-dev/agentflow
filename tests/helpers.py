"""Shared test helpers: they drive the stack through its API, the RabbitMQ management API and the docker CLI."""

import subprocess
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

API = "http://localhost:8000"
RABBITMQ_API = "http://localhost:15672/api"
ROOT = Path(__file__).resolve().parents[1]
STUB_URL = "http://github-stub:8080"


def compose(*args: str) -> str:
    return subprocess.run(["docker", "compose", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout


def wait_until(condition: Callable[[], Any], timeout: float = 60, every: float = 0.25) -> Any:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if result := condition():
                return result
        except httpx.HTTPError:
            pass  # the API can fail while a test has a datastore paused; keep polling
        time.sleep(every)
    raise TimeoutError(f"condition not met within {timeout}s")


def post_job(query: str, key: str | None = None) -> str:
    body = {"query": query, "idempotency_key": key or uuid.uuid4().hex}
    response = httpx.post(f"{API}/jobs", json=body)
    assert response.status_code == 202
    return response.json()["job_id"]


def get_job(job_id: str) -> dict[str, Any]:
    response = httpx.get(f"{API}/jobs/{job_id}", timeout=10)
    response.raise_for_status()
    return response.json()


def wait_for_status(job_id: str, *statuses: str, timeout: float = 60) -> dict[str, Any]:
    return wait_until(lambda: (job := get_job(job_id))["status"] in statuses and job, timeout)


def nodes(job: dict[str, Any]) -> list[str]:
    return [step["node"] for step in job["steps"]]


def dead_letter_count() -> int:
    queue = httpx.get(f"{RABBITMQ_API}/queues/%2F/agent.dead", auth=("guest", "guest")).json()
    return queue.get("messages", 0)


def docker_logs(name: str) -> str:
    result = subprocess.run(["docker", "logs", name], capture_output=True, text=True)
    return result.stdout + result.stderr


def container_running(name: str) -> bool:
    result = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", name], capture_output=True, text=True)
    return result.stdout.strip() == "true"
