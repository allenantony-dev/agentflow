from typing import Any

from agents.llm import get_embeddings
from agents.state import AgentState
from store.postgres import pool
from store.tracking import tracked

QUERY_PREFIX = "search_query: "  # nomic-embed-text task prefix, pairs with DOC_PREFIX in rag/ingest.py
CANDIDATES = 20
TOP_K = 5

COLUMNS = "id, path, start_line, end_line, content"
VECTOR_SQL = f"SELECT {COLUMNS} FROM chunks ORDER BY embedding <=> %s::vector LIMIT {CANDIDATES}"
# plainto_tsquery ANDs every word, so a natural-language question rarely matches; swapping & for | makes it OR.
TEXT_SQL = f"""
SELECT {COLUMNS} FROM chunks, to_tsquery('english', replace(plainto_tsquery('english', %s)::text, '&', '|')) AS q
WHERE tsv @@ q ORDER BY ts_rank(tsv, q) DESC LIMIT {CANDIDATES}
"""


def rrf(rankings: list[list[int]], k: int = 60) -> list[int]:
    """Reciprocal Rank Fusion: score(id) = sum of 1 / (k + rank) over every ranking that contains it."""
    scores: dict[int, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1 / (k + rank)
    return sorted(scores, key=scores.__getitem__, reverse=True)


def search(query: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Top candidates from each search separately: (by vector, by full text). The eval scores each on its own."""
    vector = get_embeddings().embed_query(QUERY_PREFIX + query)
    with pool().connection() as conn:
        by_vector = conn.execute(VECTOR_SQL, (str(vector),)).fetchall()
        by_text = conn.execute(TEXT_SQL, (query,)).fetchall()
    return by_vector, by_text


def fuse(by_vector: list[dict[str, Any]], by_text: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = {row["id"]: row for row in by_vector + by_text}
    return [rows[chunk_id] for chunk_id in rrf([[r["id"] for r in by_vector], [r["id"] for r in by_text]])]


@tracked("retriever")
def retriever(state: AgentState) -> AgentState:
    return {"chunks": fuse(*search(state["query"]))[:TOP_K]}
