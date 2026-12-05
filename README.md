# AgentFlow

An asynchronous, event-driven multi-agent service. `POST /jobs` stores a job and queues it on RabbitMQ.
A Celery worker runs a LangGraph workflow (router → writer) and saves the answer, and `GET /jobs/{id}` returns it.

Status: **Phase 1** (core loop). Phases 2–4 add RAG and tool agents, retries and dead-lettering, and tests.

## Run

```bash
cp .env.example .env        # add a free Gemini key from https://aistudio.google.com
docker compose up --build
```

```bash
curl localhost:8000/health
curl -X POST localhost:8000/jobs -H 'content-type: application/json' \
  -d '{"query": "Explain at-least-once delivery.", "idempotency_key": "demo-1"}'
curl localhost:8000/jobs/<job_id>
```

RabbitMQ management UI: http://localhost:15672 (guest/guest).

## Decisions so far

- **Idempotency:** `SET idem:{key} {job_id} NX GET EX 86400` claims the key, or returns the job that already holds it, in one atomic step. A repeated request gets the same job and does not enqueue again. If the broker is down, the API frees the key and returns 503, so the client can retry with the same key. Reusing a key with a different query also returns the original job: nothing checks that the query matches. Stripe rejects that case with an error, which is a possible improvement.
- **The API never imports agent code.** It publishes by task name (`send_task("run_agent")`), so it cannot call the LLM.
- **Worker settings:** `acks_late` + `reject_on_worker_lost` + `prefetch_multiplier=1`. A worker that dies mid-job leaves the message unacked, and RabbitMQ redelivers it.
- **Redelivery is safe:** the task skips jobs that already `succeeded`. Otherwise it reads the LangGraph checkpoint (`thread_id = job_id`): if the graph stopped midway, it resumes with `invoke(None)`; if the graph finished, it only records the result.
- **Fork safety:** Mongo and Postgres clients are created lazily in each worker process. The checkpoint tables are created once, in the parent, at worker start.
- **Model:** `LLM_MODEL` goes to `init_chat_model`, so switching provider is a config change. The default is `gemini-3.5-flash-lite` (free tier, about 1–2 s per call). The `gemini-3.8-flash` thinking model took 30–50 s per call on the free tier, which is too slow for a router.
