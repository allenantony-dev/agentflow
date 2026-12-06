# AgentFlow

An asynchronous, event-driven multi-agent service. `POST /jobs` stores a job and queues it on RabbitMQ.
A Celery worker runs a LangGraph multi-agent workflow and saves the answer and a per-step history. `GET /jobs/{id}` returns both.

```
                     ┌─ retrieve ─▶ retriever (pgvector + full-text, RRF) ─┐
START ─▶ router ─────┼─ tool ─────▶ tool_agent (GitHub issue search) ──────┼─▶ writer ─▶ END
                     └─ direct ────────────────────────────────────────────┘
```

Status: **Phase 2** (real agents). Phases 3–4 add retries, dead-lettering, crash-resume tests and the full README.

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
