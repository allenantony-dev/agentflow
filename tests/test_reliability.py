import subprocess
import uuid
from concurrent.futures import ThreadPoolExecutor

import httpx

from tests.helpers import (
    API,
    STUB_URL,
    compose,
    container_running,
    dead_letter_count,
    docker_logs,
    get_job,
    nodes,
    post_job,
    wait_for_status,
    wait_until,
)


def test_idempotency(start_worker):
    """Ten concurrent POSTs with one key -> one job, executed once."""
    start_worker(LLM_MODEL="fake", FAKE_ROUTE="direct")
    key = uuid.uuid4().hex
    with ThreadPoolExecutor(10) as pool:
        job_ids = set(pool.map(lambda _: post_job("idempotency test", key), range(10)))

    assert len(job_ids) == 1
    job = wait_for_status(job_ids.pop(), "succeeded")
    assert nodes(job) == ["router", "writer"]  # one execution: each node ran exactly once


def test_worker_crash(start_worker):
    """SIGKILL the worker while `writer` runs -> the redelivered job resumes at `writer`; finished nodes don't re-run."""
    slow = {"LLM_MODEL": "fake", "FAKE_ROUTE": "retrieve", "FAKE_LLM_DELAY_S": "3"}
    worker = start_worker(**slow)
    job_id = post_job("crash test")

    wait_until(lambda: nodes(get_job(job_id)) == ["router", "retriever"])  # writer is now sleeping in its LLM call
    subprocess.run(["docker", "kill", worker], check=True, capture_output=True)
    assert get_job(job_id)["status"] == "running"  # unacked: the message is still in RabbitMQ

    start_worker(**slow)
    job = wait_for_status(job_id, "succeeded")
    assert nodes(job) == ["router", "retriever", "writer"]
    assert job["answer"] == "Fake answer."


def test_dlq(start_worker):
    """GitHub down -> 5 retries -> dead, in /dlq and agent.dead -> GitHub back -> replay succeeds from the checkpoint."""
    start_worker(LLM_MODEL="fake", FAKE_ROUTE="tool", GITHUB_API_URL=STUB_URL)
    before = dead_letter_count()
    compose("--profile", "test", "stop", "github-stub")
    try:
        job_id = post_job("dlq test")
        job = wait_for_status(job_id, "dead", timeout=120)
    finally:
        compose("--profile", "test", "start", "github-stub")

    assert nodes(job) == ["router"] + ["tool_agent"] * 6  # the first attempt + 5 retries, router never re-run
    assert all(step["status"] == "error" for step in job["steps"][1:])
    assert job["error"].startswith("ConnectError")
    assert job_id in [dead["job_id"] for dead in httpx.get(f"{API}/dlq").json()]
    wait_until(lambda: dead_letter_count() == before + 1, timeout=30)  # management stats lag a few seconds

    response = httpx.post(f"{API}/jobs/{job_id}/replay")
    assert response.status_code == 202
    assert httpx.post(f"{API}/jobs/{job_id}/replay").status_code == 409  # only one replay can win

    job = wait_for_status(job_id, "succeeded")
    assert nodes(job)[-2:] == ["tool_agent", "writer"]
    assert nodes(job).count("router") == 1  # resumed at tool_agent


def test_router_validation(start_worker):
    """Invalid router output -> ValidationError -> dead at once (no retries); the worker keeps consuming."""
    worker = start_worker(LLM_MODEL="fake", FAKE_ROUTE="bogus")
    job = wait_for_status(post_job("poison test"), "dead")

    assert job["error"].startswith("ValidationError")
    assert nodes(job) == ["router"]  # a poison message is not retried
    assert container_running(worker)
    second = wait_for_status(post_job("poison test 2"), "dead")  # the same worker took the next job
    assert second["error"].startswith("ValidationError")


def test_datastore_outage(start_worker):
    """Mongo stalls mid-job -> the job retries instead of being lost, and succeeds once Mongo is back."""
    worker = start_worker(LLM_MODEL="fake", FAKE_ROUTE="direct", FAKE_LLM_DELAY_S="2")
    job_id = post_job("outage test")
    wait_for_status(job_id, "running")

    compose("pause", "mongo")
    try:
        subprocess.run(["sleep", "8"], check=True)  # longer than the 5 s Mongo socket timeout
    finally:
        compose("unpause", "mongo")

    job = wait_for_status(job_id, "succeeded", timeout=120)
    assert job["answer"] == "Fake answer."
    retries = [line for line in docker_logs(worker).splitlines() if job_id in line and "transient failure, retrying" in line]
    assert retries, "the outage should have caused at least one retry"
