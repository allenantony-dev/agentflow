"""Measure routing, retrieval and answer quality against the labeled questions in evals/questions.jsonl.

    docker compose run --rm --no-deps -T worker python -m evals.run > evals/results.md
    docker compose run --rm --no-deps -T worker python -m evals.run --retrieval-only --min-recall 0.8   # CI gate

It calls the real graph nodes (real LLM, real retrieval) outside the queue. Answers are checked by code, not by an
LLM judge: citations must be sources the writer was given, key facts must appear, and the "I don't know" reply must
come exactly when the corpus can't answer. --retrieval-only makes no LLM calls (embeddings are local).
"""

import argparse
import json
import re
import sys
import time
import uuid
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from langchain_core.exceptions import ModelError
from langchain_core.runnables import RunnableConfig

from agents.retriever import TOP_K, fuse, retriever, search
from agents.router import router
from agents.writer import IDK, writer

QUESTIONS = Path(__file__).with_name("questions.jsonl")
CITATION = re.compile(r"[\w./-]+\.(?:py|md|go):\d+-\d+")  # a `path:start-end` label anywhere in the answer
UNRESOLVED = re.compile(r"\[S\d+[^\]]*\]")  # a source ID left in the answer
RUN_ID = uuid.uuid4().hex[:8]
ROUTES = ["retrieve", "tool", "direct"]

Question = dict[str, Any]


def config(question: Question) -> RunnableConfig:
    # A fresh thread id per run, so the per-node LLM cache never returns a previous run's answer.
    return {"configurable": {"thread_id": f"eval-{RUN_ID}-{question['id']}"}}


def call_llm(call: Callable[[], Any], pace_s: float) -> Any:
    """Paced to stay under the free tier's per-minute limit; waits and retries if it's hit anyway."""
    for attempt in range(4):
        time.sleep(pace_s)
        try:
            return call()
        except ModelError as exc:
            if not exc.is_retryable or attempt == 3:
                raise
            time.sleep(30)
    raise AssertionError("unreachable")


def eval_router(questions: list[Question], pace_s: float) -> tuple[list[str], list[str]]:
    matrix: Counter[tuple[str, str]] = Counter()
    misses = []
    for q in questions:
        got = call_llm(lambda q=q: router({"query": q["question"]}, config(q))["route"], pace_s)
        matrix[q["route"], got] += 1
        if got != q["route"]:
            tag = " (ambiguous)" if q.get("ambiguous") else ""
            misses.append(f"- `{q['id']}`{tag}: expected **{q['route']}**, got **{got}**: {q['question']}")
    correct = sum(n for (want, got), n in matrix.items() if want == got)
    lines = [
        f"**Router accuracy: {correct}/{len(questions)} = {correct / len(questions):.0%}**",
        "",
        "| expected \\ got | " + " | ".join(ROUTES) + " |",
        "|---|" + "---|" * len(ROUTES),
        *[f"| {want} | " + " | ".join(str(matrix[want, got]) for got in ROUTES) + " |" for want in ROUTES],
    ]
    return lines, misses


def first_hit(rows: list[dict[str, Any]], sources: list[str]) -> int | None:
    return next((rank for rank, row in enumerate(rows, start=1) if row["path"] in sources), None)


def eval_retrieval(questions: list[Question]) -> tuple[list[str], list[str], float]:
    ranks: dict[str, list[int | None]] = {"vector only": [], "full-text only": [], "hybrid (RRF)": []}
    misses = []
    for q in questions:
        by_vector, by_text = search(q["question"])
        hybrid = fuse(by_vector, by_text)
        for mode, rows in zip(ranks, (by_vector, by_text, hybrid), strict=True):
            ranks[mode].append(first_hit(rows, q["sources"]))
        if (rank := first_hit(hybrid, q["sources"])) is None or rank > TOP_K:
            misses.append(f"- `{q['id']}`: expected {q['sources']}, hybrid rank {rank}: {q['question']}")
    lines = [f"| search | recall@{TOP_K} | MRR |", "|---|---|---|"]
    for mode, found in ranks.items():
        recall = sum(1 for r in found if r is not None and r <= TOP_K) / len(found)
        mrr = sum(1 / r for r in found if r is not None) / len(found)
        lines.append(f"| {mode} | {recall:.2f} | {mrr:.2f} |")
    hybrid_recall = sum(1 for r in ranks["hybrid (RRF)"] if r is not None and r <= TOP_K) / len(questions)
    return lines, misses, hybrid_recall


def eval_answers(questions: list[Question], pace_s: float) -> tuple[list[str], list[str]]:
    """The gold route (retrieve) is given, so a routing mistake doesn't hide or excuse a bad answer."""
    answerable = correct = refused_ok = false_refusals = cited_total = cited_valid = 0
    failures = []
    for q in questions:
        state = {"query": q["question"], "route": "retrieve"}
        chunks = retriever(state, config(q))["chunks"]
        answer: str = call_llm(lambda q=q, c=chunks: writer({**state, "chunks": c}, config(q))["answer"], pace_s)
        labels = {f"{c['path']}:{c['start_line']}-{c['end_line']}" for c in chunks}
        # A source ID the writer couldn't resolve ([S9] with only 5 sources) counts as an invalid citation too.
        cited = CITATION.findall(answer) + UNRESOLVED.findall(answer)
        invalid = [c for c in cited if c not in labels]
        cited_total += len(cited)
        cited_valid += len(cited) - len(invalid)
        problems = [f"cites a source it wasn't given: {invalid}"] if invalid else []

        if q.get("answerable", True):
            answerable += 1
            missing = [alts for alts in q["facts"] if not any(a.lower() in answer.lower() for a in alts)]
            if answer == IDK:
                false_refusals += 1
                problems.append("said it doesn't know, but the answer is in the corpus")
            elif missing:
                problems.append(f"missing facts {missing}")
            elif not invalid:
                correct += 1
        elif answer == IDK:
            refused_ok += 1
        else:
            problems.append("answered a question the corpus can't answer")
        if problems:
            failures.append(f"- `{q['id']}`: {'; '.join(problems)}. Answer: {answer[:200]!r}")

    unanswerable = len(questions) - answerable
    lines = [
        "| check | result |",
        "|---|---|",
        f"| correct: all key facts, valid citations, no refusal | {correct}/{answerable} |",
        f"| wrongly said \"I don't know\" | {false_refusals}/{answerable} |",
        f"| said \"I don't know\" when the corpus can't answer | {refused_ok}/{unanswerable} |",
        f"| citations that name a source the writer was given | {cited_valid}/{cited_total} |",
    ]
    return lines, failures


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--retrieval-only", action="store_true", help="no LLM calls; for CI")
    parser.add_argument("--min-recall", type=float, help="exit 1 if hybrid recall@5 is below this")
    parser.add_argument("--pace", type=float, default=4.0, help="seconds between LLM calls (free-tier limits)")
    args = parser.parse_args()

    questions = [json.loads(line) for line in QUESTIONS.read_text().splitlines() if line.strip()]
    answerable_retrieve = [q for q in questions if q["route"] == "retrieve" and q.get("answerable", True)]
    out = [f"# Eval results ({len(questions)} labeled questions)", ""]

    if not args.retrieval_only:
        lines, misses = eval_router(questions, args.pace)
        out += ["## Routing", "", *lines, "", "Misrouted:" if misses else "No misroutes.", *misses, ""]

    lines, misses, hybrid_recall = eval_retrieval(answerable_retrieve)
    out += [
        f"## Retrieval ({len(answerable_retrieve)} questions with a known source file)",
        "",
        f"A hit means a chunk from an expected file is in the top {TOP_K}. README chunks don't count.",
        "",
        *lines, "", "Hybrid misses:" if misses else "No hybrid misses.", *misses, "",
    ]

    if not args.retrieval_only:
        retrieve = [q for q in questions if q["route"] == "retrieve"]
        lines, failures = eval_answers(retrieve, args.pace)
        out += [f"## Answers ({len(retrieve)} retrieve questions)", "", *lines, "",
                "Failures:" if failures else "No failures.", *failures, ""]

    print("\n".join(out))
    if args.min_recall is not None and hybrid_recall < args.min_recall:
        print(f"FAIL: hybrid recall@{TOP_K} {hybrid_recall:.2f} < {args.min_recall}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
