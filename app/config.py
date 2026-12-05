from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    llm_model: str = "google_genai:gemini-3.5-flash-lite"
    rabbitmq_url: str = "amqp://guest:guest@rabbitmq:5672//"
    redis_url: str = "redis://redis:6379/0"
    postgres_url: str = "postgresql://agentflow:agentflow@postgres:5432/agentflow"
    mongo_url: str = "mongodb://mongo:27017"
    mongo_db: str = "agentflow"
    idempotency_ttl_s: int = 86400


settings = Settings()
