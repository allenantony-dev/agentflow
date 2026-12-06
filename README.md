# AgentFlow

An asynchronous, event-driven multi-agent service. `POST /jobs` stores a job and queues it on RabbitMQ.
A Celery worker runs a LangGraph multi-agent workflow and saves the answer and a per-step history. `GET /jobs/{id}` returns both.

```
                     ┌─ retrieve ─▶ retriever (pgvector + full-text, RRF) ─┐
START ─▶ router ─────┼─ tool ─────▶ tool_agent (GitHub issue search) ──────┼─▶ writer ─▶ END
                     └─ direct ────────────────────────────────────────────┘
```

Status: **Phase 3** (reliability). Phase 4 adds the automated test suite and the full README.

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
curl -N localhost:8000/jobs/<job_id>/events      # live server-sent events until the job finishes
curl localhost:8000/dlq                          # dead jobs
curl -X POST localhost:8000/jobs/<job_id>/replay # dead -> queued; resumes from the last finished node
```

Example queries, one per route:

```bash
# direct:   "What is a dead-letter queue?"
# retrieve: "How does AgentFlow handle duplicate requests with the same idempotency key?"
# tool:     "Are there open GitHub issues about timeouts in encode/httpx?"
```

At startup a one-shot `ingest` service indexes this repo's own code and docs (`python -m rag.ingest /app`).

RabbitMQ management UI: http://localhost:15672 (guest/guest).

## Decisions so far

- **Idempotency:** `SET idem:{key} {job_id} NX GET EX 86400` claims the key, or returns the job that already holds it, in one atomic step. A repeated request gets the same job and does not enqueue again. If the broker is down, the API frees the key and returns 503, so the client can retry with the same key. Reusing a key with a different query also returns the original job: nothing checks that the query matches. Stripe rejects that case with an error, which is a possible improvement.
- **The API never imports agent code.** It publishes by task name (`send_task("run_agent")`), so it cannot call the LLM.
- **Worker settings:** `acks_late` + `reject_on_worker_lost` + `prefetch_multiplier=1`. A worker that dies mid-job leaves the message unacked, and RabbitMQ redelivers it.
- **Redelivery is safe:** the task skips jobs that already `succeeded`. Otherwise it reads the LangGraph checkpoint (`thread_id = job_id`): if the graph stopped midway, it resumes with `invoke(None)`; if the graph finished, it only records the result.
- **Fork safety:** Mongo and Postgres clients are created lazily in each worker process. The checkpoint tables are created once, in the parent, at worker start.
- **Model:** `LLM_MODEL` goes to `init_chat_model`, so switching provider is a config change. The default is `gemini-3.5-flash-lite` (free tier, about 1–2 s per call). The `gemini-3.8-flash` thinking model took 30–50 s per call on the free tier, which is too slow for a router.
- **RAG:** files are split into 50-line chunks and embedded with `nomic-embed-text`, which runs locally in Ollama (free, no key). The retriever takes the top 20 by pgvector cosine distance and the top 20 by Postgres full-text `ts_rank`, fuses them with Reciprocal Rank Fusion (k=60) and keeps 5. Full-text search ORs the query words: `plainto_tsquery` ANDs them, so a natural-language question would almost never match. Ingest replaces the whole index in one transaction.
- **Tool agent:** `search_github_issues` is a `@tool` with a Pydantic schema. The repo name must match `owner/name` before it reaches the URL, because an LLM wrote it. `tool_choice` forces the call, so the node always makes exactly one LLM call and one HTTP call (10 s timeout).
- **Grounded writer:** on `retrieve` and `tool` it answers only from the sources and cites `[path:start-end]` or the issue URL. If the sources don't cover the question, it returns exactly `I don't know based on the available sources.`
- **Execution tracking:** `@tracked(name)` records each node run (timing, `ok`/`error`, error text) with a Mongo `$push`, and records failures too. It deliberately doesn't use `functools.wraps`: LangGraph passes `config` (which holds the job id) only to functions whose signature has it.
- **Retries:** `is_transient()` decides. Model errors use LangChain's provider-neutral `is_retryable` flag (429, 5xx, timeouts, connection errors). httpx errors are transient on 429, 5xx, connection and timeout errors, and on GitHub's 403 with `x-ratelimit-remaining: 0`. Transient errors are re-raised as `TransientError`, the only type `autoretry_for` covers, with exponential backoff, full jitter, a 60 s cap and 5 retries. SDK retries are off (`max_retries=0`), so Celery is the only layer that retries.
- **Dead-lettering:** after the last retry, or at once for an error no retry can fix (a poison message, such as a validation error), the job becomes `dead` and the task raises `Reject(requeue=False)`. With `acks_late`, RabbitMQ re-routes the message through the `dlx` exchange into `agent.dead`. Mongo is the source of truth: `GET /dlq` reads it, and replay re-enqueues from it. `agent.dead` stays as an audit trail, so a replayed job's old message remains there.
- **Replay:** an atomic `dead → queued` compare-and-set, so two concurrent replays can't enqueue a job twice (the second gets 409).
- **Resume, not restart:** every retry, redelivery and replay resumes from the LangGraph checkpoint. Verified: a worker SIGKILLed during `writer` came back with `resuming from checkpoint, next=["writer"]`; `router` and `retriever` did not run again.
- **LLM-result cache:** each node's LLM output is stored at `llm:{job_id}:{node}` (24 h). The checkpoint covers nodes that finished; the cache covers a node that got its LLM answer and then failed. Measured: a tool failing 6 times in a row cost 2 Gemini calls, not 12.
- **Time limits:** soft 120 s (raised inside the task, treated as transient), hard 150 s. `recursion_limit=12` stops graph loops; the time limits stop calls that hang.
- **Events:** nodes and status changes publish to the Redis channel `job:{id}`. `GET /jobs/{id}/events` uses FastAPI's built-in SSE with async Redis, so a client doesn't hold a thread. It subscribes before reading the current status from Mongo, so no event falls between the two, and it closes when the job finishes.
- **Logs:** every line is JSON with `job_id` and `node`, taken from context variables set by the task and the node wrapper. Celery's own logs are formatted the same way, through its `setup_logging` signal.
- **Fake model:** `LLM_MODEL=fake` (with `FAKE_ROUTE` and `FAKE_LLM_DELAY_S`) runs the whole pipeline without a key. It's used to time a worker kill and to produce invalid router output.
- **Upgrading from Phase 2:** the `agent` queue gained a dead-letter argument, and RabbitMQ refuses to redeclare a queue with different arguments. Stop `api` and `worker`, run `docker compose exec rabbitmq rabbitmqctl delete_queue agent`, then start them again.
