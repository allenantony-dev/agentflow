from functools import cache

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel

from app.config import settings


@cache
def get_llm() -> BaseChatModel:
    # The provider comes from LLM_MODEL ("google_genai:...", "anthropic:...", "ollama:..."), so no code change to switch.
    return init_chat_model(settings.llm_model, timeout=30)
