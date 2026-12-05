from typing import Any

from celery import Celery
from celery.signals import worker_init
from langgraph.checkpoint.postgres import PostgresSaver

from app.config import settings

app = Celery("agentflow", broker=settings.rabbitmq_url, backend=settings.redis_url, include=["worker.tasks"])
app.conf.update(
    task_default_queue="agent",
    task_acks_late=True,  # ack only after the task finishes, so a crash mid-job means redelivery
    task_reject_on_worker_lost=True,  # a killed child process requeues the message instead of acking it
    worker_prefetch_multiplier=1,  # one unacked message per process: long LLM jobs don't pile up on a busy worker
    broker_connection_retry_on_startup=True,
)


@worker_init.connect
def create_checkpoint_tables(**_: Any) -> None:
    # Runs once in the parent before the pool forks, so the children never race on the migration.
    with PostgresSaver.from_conn_string(settings.postgres_url) as saver:
        saver.setup()
