import json
import logging
from collections.abc import Callable
from functools import cache
from typing import Any

from langchain.chat_models import init_chat_model
from langchain.embeddings import init_embeddings
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel

from agents.fake_llm import FakeChatModel
from app.config import settings
from app.logs import job_id_var, node_var
from store.redis import client as redis

log = logging.getLogger(__name__)
CACHE_TTL_S = 86400


@cache
def get_llm() -> BaseChatModel:
    if settings.llm_model == "fake":
        return FakeChatModel(delay_s=settings.fake_llm_delay_s, route=settings.fake_route)
    # The provider comes from LLM_MODEL ("google_genai:...", "anthropic:...", "ollama:..."), so no code change to switch.
    # max_retries=0: Celery owns retries. SDK retries on top of Celery's would multiply (6 x 6 attempts) and hide in one call.
    return init_chat_model(settings.llm_model, timeout=30, max_retries=0)


@cache
def get_embeddings() -> Embeddings:
    return init_embeddings(settings.embedding_model, base_url=settings.ollama_url)


def cached_llm_call(call: Callable[[], Any]) -> Any:
    """Run a node's LLM call once per job: a retried or redelivered job reuses the stored result.

    The checkpoint only covers nodes that finished; this covers a node that got its LLM answer and then
    failed (e.g. GitHub timed out after the tool call was chosen). `call` must return JSON-serializable data.
    """
    key = f"llm:{job_id_var.get()}:{node_var.get()}"
    if (hit := redis.get(key)) is not None:
        log.info("llm cache hit", extra={"key": key})
        return json.loads(hit)
    result = call()
    redis.set(key, json.dumps(result), ex=CACHE_TTL_S)
    return result
