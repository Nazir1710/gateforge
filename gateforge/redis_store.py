"""Token buckets shared by every gateway replica, updated atomically inside Redis."""

import asyncio
import logging
import math
from collections.abc import Callable, Sequence

from redis.asyncio import BlockingConnectionPool, Redis
from redis.asyncio.connection import parse_url
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff
from redis.exceptions import RedisError

from gateforge.ratelimit import EPSILON, Bucket, Consumption, StoreUnavailable
from gateforge.observability import safely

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
  if saved[1] or saved[2] then
    if not tonumber(saved[1]) or not tonumber(saved[2]) or
       not (tokens >= 0 and tokens <= 1000000 and math.abs(updated_at) <= 9007199254740991) then
      return redis.error_reply('Invalid rate limit state')
    end
  end
  tokens = math.min(capacity, tokens + math.max(0, now - updated_at) * rate / 1000000)
  if tokens < 1 - epsilon then
    allowed = 0
  end
  states[i] = {tokens, math.max(updated_at, now), capacity, rate}
end

local reply = {allowed}
local writes = {}
for i, key in ipairs(KEYS) do
  local tokens, updated_at, capacity, rate = unpack(states[i])
  if allowed == 1 then
    tokens = math.max(0, tokens - 1)
    local fields = {key, 'tokens', string.format('%.17g', tokens),
                    'updated_at', string.format('%.0f', updated_at)}
    -- Include any time until the stored clock catches up after a backward step.
    local ttl = math.ceil((capacity - tokens) / rate * 1000 + (updated_at - now) / 1000) + 1000
    -- Lua isolates commands but cannot roll back a write if a later command is denied.
    if not redis.acl_check_cmd('HSET', unpack(fields)) or not redis.acl_check_cmd('PEXPIRE', key, ttl) then
      return redis.error_reply('Rate limit write forbidden')
    end
    writes[i] = {fields, ttl}
  end
  -- Redis truncates Lua numbers to integers, so fractions travel as strings.
  reply[i + 1] = string.format('%.17g', tokens)
end
for i, write in ipairs(writes) do
  redis.call('HSET', unpack(write[1]))
  redis.call('PEXPIRE', KEYS[i], write[2])
end
return reply
"""


def create_redis(url: str, *, timeout: float, max_connections: int) -> Redis:
    """A binary client whose time bounds and no-retry policy URL options cannot override."""
    try:
        options = parse_url(url)
        # URL options ordinarily win over keyword arguments in from_url().
        options.update(socket_timeout=timeout, socket_connect_timeout=timeout,
                       retry=Retry(NoBackoff(), 0), retry_on_error=[], retry_on_timeout=False,
                       max_connections=max_connections, timeout=timeout, decode_responses=False)
        # A blocking pool queues a burst for a free connection instead of failing it.
        return Redis.from_pool(BlockingConnectionPool(**options))
    except (ValueError, TypeError):
        raise ValueError("Invalid Redis connection configuration") from None


class RedisStore:
    def __init__(self, url: str, *, prefix: str = KEY_PREFIX, timeout: float = TIMEOUT,
                 max_connections: int = 32, clock: Callable[[], float] | None = None,
                 on_failure: Callable[[str], None] | None = None):
        """``clock`` replaces the Redis server clock and exists for deterministic tests."""
        # No automatic retries: replaying a script whose reply was lost would charge twice.
        self._redis = create_redis(url, timeout=timeout, max_connections=max_connections)
        self._script = self._redis.register_script(CONSUME_SCRIPT)
        self._prefix = prefix
        self._timeout = timeout
        self._clock = clock
        self._on_failure = on_failure

    async def consume(self, buckets: Sequence[Bucket]) -> Consumption:
        args = ["" if self._clock is None else round(self._clock() * 1_000_000), EPSILON]
        for bucket in buckets:
            args += [bucket.limit.capacity, bucket.limit.refill_rate]
        try:
            # Bounds the whole operation: pool wait, connecting and reloading the script.
            async with asyncio.timeout(self._timeout):
                reply = await self._script(keys=[self._prefix + b.key for b in buckets], args=args)
            if (not isinstance(reply, (list, tuple)) or len(reply) != len(buckets) + 1
                    or type(reply[0]) is not int or reply[0] not in (0, 1)):
                raise ValueError("Invalid rate limit reply")
            tokens = tuple(float(value) for value in reply[1:])
            if any(not math.isfinite(value) or not 0 <= value <= bucket.limit.capacity
                   for bucket, value in zip(buckets, tokens, strict=True)):
                raise ValueError("Invalid rate limit token count")
        except (RedisError, OSError, TimeoutError, ValueError, TypeError, OverflowError) as exc:
            # Exception text can contain connection details, so log only its type.
            safely(logger.warning, "Rate limit store unavailable (%s)", type(exc).__name__)
            if self._on_failure is not None:
                safely(self._on_failure, "consume")
            raise StoreUnavailable from exc
        return Consumption(bool(reply[0]), tokens)

    async def ready(self) -> bool:
        try:
            async with asyncio.timeout(self._timeout):
                if await self._redis.ping() is True:
                    return True
        except (RedisError, OSError, TimeoutError, TypeError, ValueError):
            pass
        if self._on_failure is not None:
            safely(self._on_failure, "ping")
        return False

    async def aclose(self) -> None:
        await self._redis.aclose()
