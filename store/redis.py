import json
from typing import Any

from redis import Redis
from redis.asyncio import Redis as AsyncRedis

from app.config import settings

# redis-py's connection pool is fork-safe (it reconnects in a forked child), so a module-level client is fine.
client = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)
# For the SSE endpoint: an async pub/sub subscriber waits without holding a thread per client.
async_client = AsyncRedis.from_url(settings.redis_url, decode_responses=True)


def events_channel(job_id: str) -> str:
    return f"job:{job_id}"


def publish_event(job_id: str, event: dict[str, Any]) -> None:
    # Pub/sub is fire-and-forget: nobody listening means the event is dropped. Mongo stays the source of truth.
    client.publish(events_channel(job_id), json.dumps(event))
