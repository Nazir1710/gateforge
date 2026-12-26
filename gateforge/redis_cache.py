"""Response cache shared by gateway replicas. Failures mean "no cache", never an error.

Total size is bounded by the Redis server's ``maxmemory``, so use a server dedicated to
caching: filling the rate limiter's Redis would make the limiter reject every request.
"""

import asyncio
import json
import logging
import secrets

from redis.exceptions import RedisError

from gateforge.cache import CacheEntry, CacheUnavailable
from gateforge.redis_store import create_redis

logger = logging.getLogger(__name__)

KEY_PREFIX = "gateforge:cache:"
TIMEOUT = 0.25


def encode(generation: str, entry: CacheEntry) -> bytes:
    """A JSON head and a raw body. Deliberately not pickle: reading it cannot run code."""
    head = json.dumps([
        generation, entry.status, entry.stored_at, entry.initial_age,
        [[key.decode("latin-1"), value.decode("latin-1")] for key, value in entry.headers],
    ]).encode()
    return len(head).to_bytes(4, "big") + head + entry.body


def decode(generation: str, raw: bytes) -> CacheEntry | None:
    """None for another generation or anything malformed."""
    try:
        length = int.from_bytes(raw[:4], "big")
        stored_generation, status, stored_at, age, headers = json.loads(raw[4:4 + length])
        if stored_generation != generation or status != 200:
            return None
        pairs = tuple((key.encode("latin-1"), value.encode("latin-1")) for key, value in headers)
        return CacheEntry(status, pairs, raw[4 + length:], float(stored_at), int(age))
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        return None


class RedisCache:
    def __init__(self, url: str, *, prefix: str = KEY_PREFIX, timeout: float = TIMEOUT,
                 max_connections: int = 32):
        self._redis = create_redis(url, timeout=timeout, max_connections=max_connections)
        self._prefix = prefix
        self._timeout = timeout

    def _generation_key(self, service: str) -> str:
        return f"{self._prefix}{service}:generation"

    async def _run(self, operation):
        try:
            async with asyncio.timeout(self._timeout):
                return await operation()
        except (RedisError, OSError, TimeoutError) as exc:
            # Exception text can contain connection details, so log only its type.
            logger.warning("Response cache unavailable (%s)", type(exc).__name__)
            raise CacheUnavailable from exc

    async def lookup(self, service: str, key: str) -> tuple[str, CacheEntry | None]:
        async def read():
            async with self._redis.pipeline(transaction=True) as pipe:
                # Random tokens, not a counter: if Redis evicts the generation key, the new
                # token matches no old entry, so invalidated data cannot come back.
                pipe.set(self._generation_key(service), secrets.token_hex(8), nx=True)
                pipe.get(self._generation_key(service))
                pipe.get(f"{self._prefix}{service}:{key}")
                return await pipe.execute()

        _, generation, raw = await self._run(read)
        generation = generation.decode("latin-1")
        return generation, None if raw is None else decode(generation, raw)

    async def put(self, service: str, key: str, generation: str, entry: CacheEntry, ttl: float) -> None:
        milliseconds = int(ttl * 1000)
        if milliseconds > 0:
            payload = encode(generation, entry)
            await self._run(lambda: self._redis.set(f"{self._prefix}{service}:{key}", payload, px=milliseconds))

    async def invalidate(self, service: str) -> None:
        await self._run(lambda: self._redis.set(self._generation_key(service), secrets.token_hex(8)))

    async def aclose(self) -> None:
        await self._redis.aclose()
