"""Response cache shared by gateway replicas. Failures mean "no cache", never an error.

Total size is bounded by the Redis server's ``maxmemory``, so use a server dedicated to
caching: filling the rate limiter's Redis would make the limiter reject every request.
"""

import asyncio
import json
import logging
import math
import re
import secrets
from collections.abc import Callable

from redis.exceptions import RedisError

from gateforge.cache import CacheEntry, CacheUnavailable
from gateforge.cache_policy import TOKEN
from gateforge.observability import safely
from gateforge.redis_store import create_redis

logger = logging.getLogger(__name__)

KEY_PREFIX = "gateforge:cache:"
TIMEOUT = 0.25
GENERATION = re.compile(rb"[0-9a-f]{16}")
HEADER_NAME = re.compile(TOKEN.pattern.encode("ascii"))  # Lowercase, as entries store them.
STORE_SCRIPT = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then
  return 0
end
redis.call('SET', KEYS[2], ARGV[2], 'PX', ARGV[3])
return 1
"""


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
        if (stored_generation != generation or type(status) is not int or status != 200
                or type(stored_at) not in (int, float) or not math.isfinite(stored_at)
                or type(age) is not int or age < 0 or not isinstance(headers, list)):
            return None
        pairs = tuple((key.encode("latin-1"), value.encode("latin-1")) for key, value in headers)
        if any(not HEADER_NAME.fullmatch(key) or any(byte in value for byte in (b"\r", b"\n", b"\0"))
               for key, value in pairs):
            return None
        return CacheEntry(status, pairs, raw[4 + length:], float(stored_at), age)
    except (ValueError, TypeError, AttributeError, RecursionError, OverflowError):
        return None


class RedisCache:
    def __init__(self, url: str, *, prefix: str = KEY_PREFIX, timeout: float = TIMEOUT,
                 max_connections: int = 32, on_failure: Callable[[str], None] | None = None):
        self._redis = create_redis(url, timeout=timeout, max_connections=max_connections)
        self._store = self._redis.register_script(STORE_SCRIPT)
        self._prefix = prefix
        self._timeout = timeout
        self._on_failure = on_failure

    def _generation_key(self, service: str) -> str:
        return f"{self._prefix}{service}:generation"

    async def _run(self, name, operation):
        try:
            async with asyncio.timeout(self._timeout):
                return await operation()
        except (CacheUnavailable, RedisError, OSError, TimeoutError, TypeError, ValueError) as exc:
            # Exception text can contain connection details, so log only its type.
            safely(logger.warning, "Response cache unavailable (%s)", type(exc).__name__)
            if self._on_failure is not None:
                safely(self._on_failure, name)
            raise CacheUnavailable from exc

    async def lookup(self, service: str, key: str) -> tuple[str, CacheEntry | None]:
        async def read():
            async with self._redis.pipeline(transaction=True) as pipe:
                # Random tokens, not a counter: if Redis evicts the generation key, the new
                # token matches no old entry, so invalidated data cannot come back.
                pipe.set(self._generation_key(service), secrets.token_hex(8), nx=True)
                pipe.get(self._generation_key(service))
                pipe.get(f"{self._prefix}{service}:{key}")
                _, generation, raw = await pipe.execute()
                if not isinstance(generation, bytes) or not GENERATION.fullmatch(generation):
                    raise CacheUnavailable("Invalid cache generation")
                return generation.decode("ascii"), raw

        generation, raw = await self._run("lookup", read)
        return generation, None if raw is None else decode(generation, raw)

    async def put(self, service: str, key: str, generation: str, entry: CacheEntry, ttl: float) -> bool:
        milliseconds = int(ttl * 1000)
        if milliseconds <= 0:
            return False
        payload = encode(generation, entry)
        result = await self._run("put", lambda: self._store(
            keys=[self._generation_key(service), f"{self._prefix}{service}:{key}"],
            args=[generation, payload, milliseconds],
        ))
        return result == 1

    async def invalidate(self, service: str) -> None:
        await self._run("invalidate", lambda: self._redis.set(self._generation_key(service), secrets.token_hex(8)))

    async def aclose(self) -> None:
        await self._redis.aclose()
