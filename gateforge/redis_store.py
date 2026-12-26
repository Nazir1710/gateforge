"""Token buckets shared by every gateway replica, updated atomically inside Redis."""

import asyncio
import logging
from collections.abc import Callable, Sequence

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from gateforge.ratelimit import EPSILON, Bucket, Consumption, StoreUnavailable

logger = logging.getLogger(__name__)

KEY_PREFIX = "gateforge:ratelimit:"
TIMEOUT = 0.5

# Redis runs a script without interleaving other commands, which makes the
# read-refill-consume-write sequence atomic across all gateway replicas.
#   KEYS: one hash per bucket
#   ARGV: clock override in microseconds ('' uses the server clock), epsilon,
#         then capacity and refill rate for each key
CONSUME_SCRIPT = """
local now = tonumber(ARGV[1])
if not now then
  local server_time = redis.call('TIME')
  now = tonumber(server_time[1]) * 1000000 + tonumber(server_time[2])
end
local epsilon = tonumber(ARGV[2])

local states = {}
local allowed = 1
for i, key in ipairs(KEYS) do
  local capacity = tonumber(ARGV[2 * i + 1])
  local rate = tonumber(ARGV[2 * i + 2])
  local saved = redis.call('HMGET', key, 'tokens', 'updated_at')
  local tokens = tonumber(saved[1]) or capacity
  local updated_at = tonumber(saved[2]) or now
  tokens = math.min(capacity, tokens + math.max(0, now - updated_at) * rate / 1000000)
  if tokens < 1 - epsilon then
    allowed = 0
  end
  states[i] = {tokens, math.max(updated_at, now), capacity, rate}
end

local reply = {allowed}
for i, key in ipairs(KEYS) do
  local tokens, updated_at, capacity, rate = unpack(states[i])
  if allowed == 1 then
    tokens = math.max(0, tokens - 1)
    redis.call('HSET', key, 'tokens', string.format('%.17g', tokens),
               'updated_at', string.format('%.0f', updated_at))
    -- Expire once the bucket would be full again, plus a second of margin.
    redis.call('PEXPIRE', key, math.ceil((capacity - tokens) / rate * 1000) + 1000)
  end
  -- Redis truncates Lua numbers to integers, so fractions travel as strings.
  reply[i + 1] = string.format('%.17g', tokens)
end
return reply
"""


class RedisStore:
    def __init__(self, url: str, *, prefix: str = KEY_PREFIX, timeout: float = TIMEOUT,
                 max_connections: int = 32, clock: Callable[[], float] | None = None):
        """``clock`` replaces the Redis server clock and exists for deterministic tests."""
        # No automatic retries: replaying a script whose reply was lost would charge twice.
        # A blocking pool queues a burst for a free connection instead of failing it.
        self._redis = Redis.from_pool(BlockingConnectionPool.from_url(
            url, socket_timeout=timeout, socket_connect_timeout=timeout,
            retry=Retry(NoBackoff(), 0), max_connections=max_connections, timeout=timeout,
        ))
        self._script = self._redis.register_script(CONSUME_SCRIPT)
        self._prefix = prefix
        self._timeout = timeout
        self._clock = clock

    async def consume(self, buckets: Sequence[Bucket]) -> Consumption:
        args = ["" if self._clock is None else round(self._clock() * 1_000_000), EPSILON]
        for bucket in buckets:
            args += [bucket.limit.capacity, bucket.limit.refill_rate]
        try:
            # Bounds the whole operation: pool wait, connecting and reloading the script.
            async with asyncio.timeout(self._timeout):
                reply = await self._script(keys=[self._prefix + b.key for b in buckets], args=args)
        except (RedisError, OSError, TimeoutError) as exc:
            # Exception text can contain connection details, so log only its type.
            logger.warning("Rate limit store unavailable (%s)", type(exc).__name__)
            raise StoreUnavailable from exc
        return Consumption(bool(reply[0]), tuple(float(value) for value in reply[1:]))

    async def aclose(self) -> None:
        await self._redis.aclose()
