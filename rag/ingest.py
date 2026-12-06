"""Chunk, embed and load a folder into Postgres.

Usage: python -m rag.ingest <folder>
"""

import sys
from pathlib import Path

import httpx
import psycopg

from agents.llm import get_embeddings
from app.config import settings

EXTENSIONS = {".md", ".py", ".go"}
# The eval's own questions and results must never be in the corpus it grades: a measured leak put
# evals/results.md in the top 5 for 8 of 21 eval questions before this was excluded.
EXCLUDED_DIRS = {"evals"}
CHUNK_LINES = 50
DOC_PREFIX = "search_document: "  # nomic-embed-text expects a task prefix on documents and queries

SCHEMA = f"""
CREATE EXTENSION IF NOT EXISTS vector;
CREATE TABLE IF NOT EXISTS chunks (
    id bigserial PRIMARY KEY,
    path text NOT NULL,
    start_line int NOT NULL,
    end_line int NOT NULL,
    content text NOT NULL,
    embedding vector({settings.embedding_dim}) NOT NULL,
    tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', content)) STORED
);
CREATE INDEX IF NOT EXISTS chunks_embedding_idx ON chunks USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS chunks_tsv_idx ON chunks USING gin (tsv);
"""

Chunk = tuple[str, int, int, str]  # path, start_line, end_line, content


def chunk_folder(root: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(root.rglob("*")):
        if path.suffix not in EXTENSIONS or not path.is_file() or EXCLUDED_DIRS & set(path.relative_to(root).parts):
            continue
        lines = path.read_text(errors="replace").splitlines()
        for start in range(0, len(lines), CHUNK_LINES):
            content = "\n".join(lines[start : start + CHUNK_LINES])
            if content.strip():
                end = min(start + CHUNK_LINES, len(lines))
                chunks.append((str(path.relative_to(root)), start + 1, end, content))
    return chunks


def pull_embedding_model() -> None:
    provider, _, name = settings.embedding_model.partition(":")
    if provider == "ollama":
        # Downloads the model on first run (about 270 MB, kept in the ollama volume); a no-op after that.
        httpx.post(f"{settings.ollama_url}/api/pull", json={"model": name, "stream": False}, timeout=600).raise_for_status()


def main(folder: str) -> None:
    root = Path(folder).resolve()
    chunks = chunk_folder(root)
    pull_embedding_model()
    vectors = get_embeddings().embed_documents([f"{DOC_PREFIX}{path}\n{content}" for path, _, _, content in chunks])

    rows = [(*chunk, str(vector)) for chunk, vector in zip(chunks, vectors, strict=True)]
    # One transaction: readers see the old index until the new one is fully loaded.
    with psycopg.connect(settings.postgres_url) as conn:
        conn.execute(SCHEMA)
        conn.execute("DELETE FROM chunks")
        conn.cursor().executemany(
            "INSERT INTO chunks (path, start_line, end_line, content, embedding) VALUES (%s, %s, %s, %s, %s::vector)",
            rows,
        )
    print(f"ingested {len(rows)} chunks from {len({c[0] for c in chunks})} files in {root}")


if __name__ == "__main__":
    main(sys.argv[1])
