from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_model: str = "google_genai:gemini-3.5-flash-lite"
    embedding_model: str = "ollama:nomic-embed-text"
    embedding_dim: int = 768  # must match embedding_model; it fixes the vector column size
    ollama_url: str = "http://ollama:11434"
    github_token: str | None = None  # optional: raises GitHub search from 10 to 30 requests/min
    github_api_url: str = "https://api.github.com"  # point it somewhere unreachable to simulate a failing tool

    # Used only when LLM_MODEL=fake (tests and demos without an API key or quota).
    fake_route: str = "direct"
    fake_llm_delay_s: float = 0.0

    rabbitmq_url: str = "amqp://guest:guest@rabbitmq:5672//"
    redis_url: str = "redis://redis:6379/0"
    postgres_url: str = "postgresql://agentflow:agentflow@postgres:5432/agentflow"
    mongo_url: str = "mongodb://mongo:27017"
    mongo_db: str = "agentflow"
    idempotency_ttl_s: int = 86400


settings = Settings()
