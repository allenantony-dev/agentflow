from functools import cache

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import settings


@cache
def pool() -> ConnectionPool:
    # Created lazily in each worker process: a Postgres connection must not cross a fork.
    # Shared by the checkpointer and the retriever; a process runs one job at a time, so 2 is enough.
    return ConnectionPool(
        settings.postgres_url,
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
        open=True,
    )
