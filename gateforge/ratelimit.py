"""Token bucket policy, the storage interface and the decision returned to callers.

A bucket holds up to ``capacity`` tokens and regains ``refill_rate`` tokens per second.
Each request takes one. Stores refill lazily from the elapsed time and write only when
they consume, so idle and rejected callers cost no writes.
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol

# Absorbs float error so that, for example, ten refills of 0.1 make one whole token.
EPSILON = 1e-9


@dataclass(frozen=True)
class RateLimit:
    capacity: int
    refill_rate: float


@dataclass(frozen=True)
class Bucket:
    key: str
    limit: RateLimit


@dataclass(frozen=True)
class Consumption:
    allowed: bool
    # Tokens left in each bucket, in request order, after any consumption.
    tokens: tuple[float, ...]


class StoreUnavailable(Exception):
    """The store cannot make a decision. Callers must reject the request."""


class RateLimitStore(Protocol):
    async def consume(self, buckets: Sequence[Bucket]) -> Consumption:
        """Atomically take one token from every bucket, or none if any is short."""

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class Decision:
    allowed: bool
    limit: int
    remaining: int
    reset_after: int
    retry_after: int

    def headers(self) -> dict[str, str]:
        headers = {
            "X-RateLimit-Limit": str(self.limit),
            "X-RateLimit-Remaining": str(self.remaining),
            "X-RateLimit-Reset": str(self.reset_after),
        }
        if not self.allowed:
            headers["Retry-After"] = str(self.retry_after)
        return headers


def whole_seconds(seconds: float) -> int:
    return max(0, math.ceil(seconds - EPSILON))


class RateLimiter:
    """Choose the buckets for a request and describe the most restrictive one."""

    def __init__(self, store: RateLimitStore, default: RateLimit,
                 services: Mapping[str, RateLimit] | None = None):
        self._store = store
        self._default = default
        self._services = dict(services or {})

    async def check(self, client: str, service: str) -> Decision:
        # The braces are a Redis Cluster hash tag: one client's buckets share a slot.
        buckets = [Bucket(f"{{{client}}}", self._default)]
        if service in self._services:
            buckets.append(Bucket(f"{{{client}}}:service:{service}", self._services[service]))

        result = await self._store.consume(buckets)
        states = [(bucket.limit, tokens) for bucket, tokens in zip(buckets, result.tokens, strict=True)]
        # Allowed: the bucket closest to empty. Rejected: the one with the longest wait.
        if result.allowed:
            limit, tokens = min(states, key=lambda state: state[1])
        else:
            limit, tokens = max(states, key=lambda state: (1 - state[1]) / state[0].refill_rate)
        return Decision(
            allowed=result.allowed,
            limit=limit.capacity,
            remaining=max(0, math.floor(tokens + EPSILON)),
            reset_after=whole_seconds((limit.capacity - tokens) / limit.refill_rate),
            retry_after=0 if result.allowed else max(1, whole_seconds((1 - tokens) / limit.refill_rate)),
        )
