"""Tests run against the real docker-compose stack (start it first: docker compose up -d).

Only the LLM (LLM_MODEL=fake) and GitHub (the github-stub service) are fakes. A test swaps the normal worker for
one started with the settings it needs, and puts the normal worker back afterwards.
"""

import subprocess
import uuid
from collections.abc import Callable, Iterator

import httpx
import pytest

from tests.helpers import API, compose, docker_logs, wait_until


@pytest.fixture(scope="session", autouse=True)
def stack() -> Iterator[None]:
    assert httpx.get(f"{API}/health").status_code == 200, "start the stack first: docker compose up -d"
    compose("--profile", "test", "up", "-d", "github-stub")
    compose("stop", "worker")  # tests start their own workers; the normal one must not steal their jobs
    yield
    compose("--profile", "test", "stop", "github-stub")
    compose("up", "-d", "--no-deps", "worker")  # --no-deps: don't re-run the one-shot ingest


@pytest.fixture
def start_worker() -> Iterator[Callable[..., str]]:
    """Returns start(**env) -> container name of a worker running with those settings; removed after the test."""
    started: list[str] = []

    def start(**env: str) -> str:
        name = f"af-test-{uuid.uuid4().hex[:8]}"
        flags = [arg for key, value in env.items() for arg in ("-e", f"{key}={value}")]
        compose("run", "-d", "--no-deps", "--name", name, *flags, "worker")
        started.append(name)
        wait_until(lambda: " ready." in docker_logs(name), timeout=60)
        return name

    yield start
    for name in started:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)
