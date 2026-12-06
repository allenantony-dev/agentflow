# Eval results (44 labeled questions)

## Routing

**Router accuracy: 44/44 = 100%**

| expected \ got | retrieve | tool | direct |
|---|---|---|---|
| retrieve | 21 | 0 | 0 |
| tool | 0 | 10 | 0 |
| direct | 0 | 0 | 13 |

No misroutes.

## Retrieval (17 questions with a known source file)

A hit means a chunk from an expected file is in the top 5. README chunks don't count.

| search | recall@5 | MRR |
|---|---|---|
| vector only | 0.88 | 0.60 |
| full-text only | 0.76 | 0.48 |
| hybrid (RRF) | 0.94 | 0.63 |

Hybrid misses:
- `r-statuses`: expected ['app/schemas.py'], hybrid rank 14: Which statuses can an AgentFlow job have?

## Answers (21 retrieve questions)

| check | result |
|---|---|
| correct: all key facts, valid citations, no refusal | 16/17 |
| wrongly said "I don't know" | 0/17 |
| said "I don't know" when the corpus can't answer | 4/4 |
| citations that name a source the writer was given | 60/60 |

Failures:
- `r-statuses`: missing facts [['running']]. Answer: 'Based on the provided sources, a job can have the following statuses:\n\n* **`queued`** [app/api.py:1-50][app/api.py:51-100]\n* **`succeeded`** [app/api.py:1-50]\n* **`dead`** [app/api.py:1-50][app/api.py'

