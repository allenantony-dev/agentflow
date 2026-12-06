from typing import Any

from celery import Celery
from celery.signals import setup_logging, worker_init
from kombu import Exchange, Queue

from app.config import settings
from app.logs import setup_logging as setup_json_logging

# Imported by the API too (to publish with the same queue declaration), so nothing here may import agent code.
app = Celery("agentflow", broker=settings.rabbitmq_url, backend=settings.redis_url, include=["worker.tasks"])

# A message the worker rejects (requeue=False) is re-routed by RabbitMQ through `dlx` into `agent.dead`.
AGENT_QUEUE = Queue("agent", Exchange("agent", type="direct"), routing_key="agent",
                    queue_arguments={"x-dead-letter-exchange": "dlx"})
DEAD_LETTER_QUEUE = Queue("agent.dead", Exchange("dlx", type="direct"), routing_key="agent")

app.conf.update(
    task_queues=[AGENT_QUEUE],  # the worker consumes only `agent`; `agent.dead` is for people, via GET /dlq
    task_default_queue="agent",
    task_acks_late=True,  # ack only after the task finishes, so a crash mid-job means redelivery
    task_reject_on_worker_lost=True,  # a killed child process requeues the message instead of acking it
    worker_prefetch_multiplier=1,  # one unacked message per process: long LLM jobs don't pile up on a busy worker
    task_soft_time_limit=120,  # raises inside the task (treated as transient): catches hung calls, not just loops
    task_time_limit=150,  # hard kill if the soft limit is ignored
    broker_connection_retry_on_startup=True,
)


@setup_logging.connect
def use_json_logging(**_: Any) -> None:
    setup_json_logging()  # connecting this signal also stops Celery from installing its own log format


@worker_init.connect
def prepare_worker(**_: Any) -> None:
    # Runs once in the parent before the pool forks, so the children never race on these.
    from langgraph.checkpoint.postgres import PostgresSaver  # imported here so the API never loads LangGraph

    with PostgresSaver.from_conn_string(settings.postgres_url) as saver:
        saver.setup()
    with app.connection_for_write() as conn:
        DEAD_LETTER_QUEUE.bind(conn).declare()  # declares the dlx exchange, the queue and the binding
