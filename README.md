# AgentFlow

[![CI](https://github.com/allenantony-dev/agentflow/actions/workflows/ci.yml/badge.svg)](https://github.com/allenantony-dev/agentflow/actions/workflows/ci.yml)

An asynchronous, event-driven multi-agent AI service. A request to `POST /jobs` returns at once with a job ID. The job
travels over RabbitMQ to a Celery worker, which runs a LangGraph workflow: a router sends each question to a hybrid-search
RAG retriever, a GitHub tool-calling agent or straight to a writer, and the writer answers with citations. The project is
built around reliability. Duplicate requests are idempotent, transient failures retry with backoff, a crashed worker's job
resumes from its last finished step, poison messages are dead-lettered and can be replayed, and every step is recorded
and streamed live. Each of these behaviors has an automated test that runs against the real services.

## Architecture

```mermaid
flowchart LR
    client([Client])
    api["FastAPI<br/>POST /jobs · GET /jobs/ID<br/>events (SSE) · /dlq · replay"]
    redis[("Redis<br/>idempotency keys<br/>LLM-result cache<br/>event pub/sub")]
    mongo[("MongoDB<br/>jobs, status, steps")]
    rabbit[["RabbitMQ<br/>queue: agent"]]
    dead[["RabbitMQ<br/>queue: agent.dead"]]
    worker["Celery worker<br/>run_agent"]
    pg[("Postgres + pgvector<br/>LangGraph checkpoints<br/>RAG chunks")]
    llm["LLM<br/>(Gemini by default)"]
    gh["GitHub<br/>search API"]
    ollama["Ollama<br/>embeddings"]

    client -->|HTTP| api
    api -->|"SET NX GET"| redis
    api -->|"insert / read"| mongo
    api -->|"publish by task name"| rabbit
    rabbit -->|"deliver, ack after finish"| worker
    worker -->|"reject: out of retries or poison"| dead
    worker -->|"status, steps"| mongo
    worker -->|"cache, events"| redis
    worker -->|"checkpoint per node, vector + full-text search"| pg
    worker --> llm
    worker --> gh
    worker --> ollama
    redis -.->|"live events"| api
```

The workflow inside the worker:

```mermaid
flowchart LR
    start((start)) --> router
    router -->|retrieve| retriever["retriever<br/>pgvector + full-text, RRF"]
    router -->|tool| tool["tool_agent<br/>search_github_issues"]
    router -->|direct| writer
    retriever --> writer
    tool --> writer
    writer --> finish((end))
```

- **router:** `with_structured_output(RouteDecision)`. Pydantic validates the route, which must be `retrieve`, `tool` or `direct`.
- **retriever:** embeds the question. Takes the top 20 by pgvector cosine distance and the top 20 by Postgres `ts_rank`, fuses them with Reciprocal Rank Fusion (k=60) and keeps 5 chunks.
- **tool_agent:** forced tool call to `search_github_issues(repo, query, limit)`, a `@tool` with a Pydantic schema. httpx with a 10 s timeout.
- **writer:** on `retrieve` and `tool`, answers only from the sources and cites `[path:start-end]` or the issue URL. The model sees the sources numbered `[S1]`…`[S5]` and cites only those IDs; code swaps each ID for its real label, so a citation can't be invented (see [Evaluation](#evaluation)). If the sources don't cover the question, it replies exactly `I don't know based on the available sources.`
- Every node is wrapped by `@tracked`, which records a step (timing, status, error), writes a JSON log line and publishes a live event. Every LLM call goes through a per-job, per-node Redis cache. LangGraph checkpoints the state to Postgres after each node.

## Run it

Needs Docker with Compose and a free Gemini API key from https://aistudio.google.com. The first start downloads the
embedding model (about 270 MB).

```bash
cp .env.example .env      # set GOOGLE_API_KEY
docker compose up -d --build
```

At startup a one-shot `ingest` service indexes this repo's own code and docs (`python -m rag.ingest /app`), so the
retriever can answer questions about AgentFlow itself.

### Every endpoint

```bash
# Health of Redis, Mongo, Postgres and RabbitMQ (503 if any is down)
curl localhost:8000/health
# {"redis":"ok","mongo":"ok","postgres":"ok","rabbitmq":"ok"}

# Create a job (202). Repeating the same idempotency_key returns the same job and doesn't queue it again.
curl -X POST localhost:8000/jobs -H 'content-type: application/json' \
  -d '{"query": "How does AgentFlow handle duplicate requests?", "idempotency_key": "demo-1"}'
# {"job_id":"84158a10...","status":"queued","steps":[],"answer":null,"error":null}

# Status, answer and per-step history
curl localhost:8000/jobs/<job_id>
# {"status":"succeeded","steps":[{"node":"router","duration_ms":573,"status":"ok",...},
#   {"node":"retriever",...},{"node":"writer",...}],"answer":"... [app/api.py:1-50] ...","error":null}

# Live progress as server-sent events; the stream closes when the job finishes
curl -N localhost:8000/jobs/<job_id>/events
# event: node    data: {"type": "node", "node": "router", "status": "ok", "duration_ms": 1555, ...}
# event: status  data: {"type": "status", "status": "succeeded", "error": null}

# Dead jobs (out of retries, or a poison message)
curl localhost:8000/dlq

# Replay a dead job: atomic dead -> queued, then resumes from its last finished node (409 if it isn't dead)
curl -X POST localhost:8000/jobs/<job_id>/replay
```

Example questions for each route:

| Route | Question |
|---|---|
| direct | `What is a dead-letter queue?` |
| retrieve | `How does AgentFlow decide whether a failed job should be retried?` |
| tool | `Are there open GitHub issues about timeouts in encode/httpx?` |

RabbitMQ management UI: http://localhost:15672 (guest/guest). Logs are one JSON object per line, with `job_id` and `node`:
`docker compose logs worker | grep '"job_id": "<job_id>"'`.

### Configuration

| Variable | Default | |
|---|---|---|
| `GOOGLE_API_KEY` | (none) | Needed for the default model |
| `LLM_MODEL` | `google_genai:gemini-3.5-flash-lite` | Any `init_chat_model` string (`anthropic:...`, `openai:...`, `ollama:...`), or `fake` |
| `EMBEDDING_MODEL` / `EMBEDDING_DIM` | `ollama:nomic-embed-text` / `768` | Changing them means re-ingesting |
| `GITHUB_TOKEN` | (none) | Optional; raises GitHub search from 10 to 30 requests/min |
| `GITHUB_API_URL` | `https://api.github.com` | Tests point it at a stub |
| `FAKE_ROUTE`, `FAKE_LLM_DELAY_S` | `direct`, `0` | Used only with `LLM_MODEL=fake` |
| `RABBITMQ_URL`, `REDIS_URL`, `POSTGRES_URL`, `MONGO_URL` | compose service names | |

## Failure modes and how they're handled

| Failure | What happens | Proof |
|---|---|---|
| **Duplicate requests** (client retries, double clicks) | `SET idem:{key} {job_id} NX GET EX 86400` claims the key or returns the job that holds it, in one atomic step. If the broker is down, the API frees the key and returns 503, so the client can retry with the same key. A worker skips a redelivered job that already succeeded. | `test_idempotency`: 10 concurrent POSTs with one key give 1 job, and each node runs once |
| **Worker crashes** (SIGKILL, OOM, node failure) | `acks_late` + `reject_on_worker_lost` + `prefetch_multiplier=1`: the message stays unacked, and RabbitMQ redelivers it. The worker reads the LangGraph checkpoint (`thread_id = job_id`) and resumes with `invoke(None)`, so nodes that finished don't run again. | `test_worker_crash`: SIGKILL during `writer`; the new worker logs `resuming from checkpoint, next=["writer"]`; steps are `router, retriever, writer`, once each |
| **LLM rate limits and other transient errors** (429, 5xx, timeouts, connection errors, GitHub's rate-limit 403, our own Mongo, Redis or Postgres blipping) | `is_transient()` classifies the error, using LangChain's provider-neutral `is_retryable` flag for model errors. Celery retries with exponential backoff, full jitter, a 60 s cap and 5 retries. SDK retries are off, so retries happen in one place. Each retry resumes from the checkpoint, and the per-node LLM cache means an LLM answer already received isn't paid for again. | `test_dlq`: 6 attempts, and the router never re-ran. By hand: 6 failed attempts cost **2** Gemini calls instead of 12. `test_datastore_outage`: Mongo paused mid-job; the job retried and succeeded |
| **Poison messages** (output that fails validation, 4xx, bugs) | Not retried: the job goes `dead` at once and the task raises `Reject(requeue=False)`. RabbitMQ re-routes the message through the `dlx` exchange into `agent.dead`. The worker keeps consuming. After a fix, `POST /jobs/{id}/replay` re-runs it from its checkpoint. | `test_router_validation`: invalid route, `ValidationError`, `dead` on attempt 1, and the same worker processes the next job. `test_dlq`: after 5 retries the job is `dead`, in `/dlq` and in `agent.dead`; replay after the fix succeeds; a second replay gets 409 |
| **Runaway loops and hung calls** | `recursion_limit=12` stops graph loops. Timeouts are layered from the inside out: httpx 10 s, LLM 30 s, Mongo socket 5 s, Celery soft limit 120 s (treated as transient), hard limit 150 s. The tool agent makes exactly one forced tool call, with no open-ended loop. | Limits are set in config. The soft and hard limits are not triggered by a test |

## Tests

They run against the real compose services. The only fakes are the LLM (`LLM_MODEL=fake`) and GitHub (the `github-stub`
service, which serves a static JSON file). Each test starts its own worker with the settings it needs. While the suite
runs, the normal worker is stopped; it's restored at the end.

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
docker compose up -d --build
.venv/bin/pytest
```

```
tests/test_reliability.py::test_idempotency PASSED                       [  7%]
tests/test_reliability.py::test_worker_crash PASSED                      [ 14%]
tests/test_reliability.py::test_dlq PASSED                               [ 21%]
tests/test_reliability.py::test_router_validation PASSED                 [ 28%]
tests/test_reliability.py::test_datastore_outage PASSED                  [ 35%]
tests/test_rrf.py::test_rrf_rewards_agreement PASSED                     [ 42%]
tests/test_rrf.py::test_rrf_scores PASSED                                [ 50%]
tests/test_rrf.py::test_rrf_single_ranking_keeps_order PASSED            [ 57%]
tests/test_rrf.py::test_rrf_empty PASSED                                 [ 64%]
tests/test_rrf.py::test_rrf_k_controls_rank_vs_agreement PASSED          [ 71%]
tests/test_writer.py::test_ids_become_labels PASSED                      [ 78%]
tests/test_writer.py::test_grouped_ids_split_into_one_label_each PASSED  [ 85%]
tests/test_writer.py::test_unknown_id_is_left_for_the_eval_to_flag PASSED [ 92%]
tests/test_writer.py::test_other_brackets_untouched PASSED               [100%]
================== 14 passed, 17 warnings in 68.12s (0:01:08) ==================
```

The 17 warnings are deprecation notices from third-party libraries running on Python 3.14 (the image uses 3.12).

## Evaluation

`evals/questions.jsonl` holds 44 labeled questions: 21 `retrieve` (17 answerable, each with the file that holds the
answer and its key facts, plus 4 the corpus can't answer), 10 `tool` and 13 `direct`, 6 of them deliberately ambiguous.
`evals/run.py` runs the real router, retriever and writer on them. Answers are checked by code, not by an LLM judge.
Full output: [evals/results.md](evals/results.md).

```bash
docker compose run --rm --no-deps -T worker python -m evals.run > evals/results.md   # ~65 LLM calls, ~5 min on the free tier
```

| What | Result |
|---|---|
| Routing accuracy | **44/44** |
| Retrieval recall@5: vector / full-text / hybrid | 0.88 / 0.76 / **0.94** |
| Retrieval MRR: vector / full-text / hybrid | 0.60 / 0.48 / **0.63** |
| Answers correct (all key facts, valid citations, no wrong refusal) | **16/17** |
| "I don't know" on questions the corpus can't answer | 4/4 |
| Citations that point to a source the writer was given | 60/60 |

The one wrong answer comes from retrieval. For "which statuses can a job have", `app/schemas.py` ranks 14th, so the
writer never sees `running` and leaves it out.

**What the eval found.**

1. **The writer made up citations.** The first run scored 7/17 correct answers and only 10 of 45 valid citations. The
   writer was citing narrower line ranges than the chunks it was given (`worker/tasks.py:58-67` inside the chunk
   `51-100`). The chunks carry no line numbers, so those ranges were guesses. A prompt telling it not to do that changed
   nothing. The fix was structural: the sources are numbered `[S1]`…`[S5]`, the model cites only those IDs, and code
   swaps each ID for its real label.
2. **The eval was leaking into its own corpus.** Ingest indexed every `.md` file, including `evals/results.md`, which
   holds the eval's questions and past answers. In 8 of 21 retrieve questions, that file was in the top 5 chunks given
   to the writer, so run 3's 17/17 couldn't be trusted. `evals/` is now excluded from ingest, and the numbers above come
   from a clean run.

| Run | Correct answers | Valid citations | |
|---|---|---|---|
| 1. Labels in the prompt | 7/17 | 10/45 | |
| 2. Plus "never write your own line numbers" | 6/17 | 10/32 | |
| 3. Source IDs, resolved by code | 17/17 | 64/64 | discarded: the corpus included the eval's own results |
| 4. Source IDs, clean corpus | **16/17** | **60/60** | |

**Retrieval.** On the clean corpus (this repo, 33 chunks), hybrid search beats both single searches on recall@5 and
MRR. On earlier versions of the corpus, vector-only search matched it on recall@5. With 17 questions, one question
changes recall by 0.06, so treat these differences as small.

**Caveats.** The 44 questions were written by the project's author. Key facts are substring checks. A "valid citation"
means the cited chunk was given to the writer, not that it supports the claim. The labels for ambiguous questions are a
judgment call. CI runs the retrieval part (no LLM calls) as a gate: hybrid recall@5 must stay at or above 0.8.

## Design trade-offs

**RabbitMQ rather than Kafka.** This is a task queue: each job goes to exactly one worker, is acknowledged per message,
retried, and dead-lettered when it can't succeed. RabbitMQ does all of that natively (per-message acks, redelivery when a
consumer dies, dead-letter exchanges, per-consumer prefetch). Kafka is a partitioned log. Consumers track an offset per
partition, so there is no per-message ack or redelivery, one slow message holds up its partition, and dead-lettering and
retry delays are left to the application. Kafka is the better choice for event streams, replaying history, many
independent consumers of the same data and very high throughput. None of those is the problem here.

**A checkpointer rather than re-running the whole job.** LLM calls are slow, cost money and don't give the same answer
twice. Re-running a job from scratch after a crash pays for every call again and can produce a different route or answer
than the attempt that failed. With `PostgresSaver`, the graph state is saved after every node under `thread_id = job_id`.
A retry, redelivery or replay resumes at the first node that didn't finish. The cost is one Postgres write per node and a
dependency on LangGraph's checkpoint format. The checkpoint doesn't cover a node that got its LLM answer and then failed
(for example, GitHub timed out after the tool arguments were chosen). The per-node LLM cache fills that gap.

**Other choices**
- **The API never imports agent code.** It publishes by task name and shares only the Celery app object, so both sides declare the queue the same way, dead-letter settings included. The API can't call the LLM, and it stays small.
- **Mongo is the source of truth for job state**; `agent.dead` is the broker-level audit trail. `/dlq` and replay read Mongo, which is easy to query and holds the whole job.
- **Hybrid retrieval.** Vectors catch paraphrases but miss exact identifiers (`acks_late`, `SET NX`); full-text search is the opposite. RRF fuses their rankings without normalizing scores that live on different scales.
- **Local embeddings** (Ollama `nomic-embed-text`) cost nothing and have no rate limit during ingest.
- **SSE over WebSockets:** the updates only go one way. The endpoint subscribes to Redis before reading the current status, so no event falls between the two.

## Known limitations

- **A job that crashes the worker every time is redelivered forever.** Celery's retry count only increases on retries, not redeliveries. Fix: a RabbitMQ quorum queue with `x-delivery-limit`, or an attempt counter in Mongo.
- **The cache can serve a stale answer after a fix.** Replaying within 24 h reuses cached LLM outputs from before the fix. Fix: add a prompt or model version to the cache key, or clear the job's keys on replay.
- **Paying for an LLM call twice is unlikely, not impossible.** A crash between the LLM answer and the cache write still pays twice. Delivery is at-least-once, so the system is idempotent and resumable, not exactly-once.
- **Pub/sub drops events nobody is listening for.** The SSE endpoint sends the current status first, but can't send node events it missed. Redis Streams with `Last-Event-ID` would fix that.
- **Status writes aren't fenced.** If a worker's connection drops while it keeps running, RabbitMQ redelivers the job, and two workers can briefly write the same job. Fix: fencing tokens (conditional updates on a version number).
- **Celery retries wait inside the worker.** A message waiting out its backoff is held unacked in the worker. At scale, retry queues (where the delay is a message TTL that dead-letters back to the main queue) are better.
- **Retrieval:** fixed 50-line chunks with no overlap; ingest re-embeds everything at startup (fine for this repo, not for a large corpus); a citation is guaranteed to point to a source the writer was given, but not that the source supports the claim (the writer once misquoted `>= 500` as "505 or higher").
- **Tool output is untrusted.** Issue bodies go into the writer's prompt. The damage is limited: the writer has no tools, and bodies are cut to 500 characters.
- **Not tested:** the Celery time limits, a real LLM 429, and GitHub's rate-limit 403.

## Choices where the spec was open

- **Gemini instead of Anthropic,** because Gemini's free tier needs no billing. `init_chat_model` makes this a one-line config change. `gemini-3.5-flash-lite` answers in about 1–2 s; a "thinking" Flash model took 30–50 s per call on the free tier.
- **Poison messages go to `dead` at once,** not after 5 retries; `failed` is kept for a broker that's down when a job is created. While waiting for a retry, a job shows `queued`.
- **Reusing an idempotency key with a different query** returns the original job. Stripe rejects that case with an error, which would be a reasonable improvement.
- **The RAG corpus is this repo.** The tool agent makes exactly one forced call. The writer's "I don't know" reply is normalized to the exact sentence.
- **`LLM_MODEL=fake`** is a real, config-selected model, because the worker runs in its own container and can't be monkeypatched from a test.

## Layout

```
app/       api.py (routes), schemas.py, config.py, logs.py (JSON logs)
worker/    celery_app.py (queues, dead-letter exchange, limits), tasks.py (run_agent, retry rules)
agents/    graph.py, state.py, router.py, retriever.py, tools.py, writer.py, llm.py (model + cache), fake_llm.py
rag/       ingest.py (chunk, embed, load)
store/     redis.py, mongo.py, postgres.py, tracking.py (steps, status, events)
tests/     test_reliability.py, test_rrf.py, test_writer.py, github_stub/
evals/     questions.jsonl (44 labeled questions), run.py, results.md
```
