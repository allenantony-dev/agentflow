from redis import Redis

from app.config import settings

# redis-py's connection pool is fork-safe (it reconnects in a forked child), so a module-level client is fine.
client = Redis.from_url(settings.redis_url, decode_responses=True, socket_timeout=5)
