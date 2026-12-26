"""Process-local token buckets for development and single-worker deployments."""

import time
from collections.abc import Callable, Sequence

from gateforge.ratelimit import EPSILON, Bucket, Consumption

SWEEP_INTERVAL = 60.0


class MemoryStore:
    """State is per process, so each worker or replica enforces its own limits."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        # key -> (tokens, updated_at, full_at)
        self._buckets: dict[str, tuple[float, float, float]] = {}
        self._next_sweep = clock() + SWEEP_INTERVAL

    def __len__(self) -> int:
        return len(self._buckets)

    async def consume(self, buckets: Sequence[Bucket]) -> Consumption:
        # No await between reading and writing: this is atomic on a single event loop.
        now = self._clock()
        self._sweep(now)

        states = []
        for bucket in buckets:
            capacity, rate = bucket.limit.capacity, bucket.limit.refill_rate
            tokens, updated_at, _ = self._buckets.get(bucket.key, (capacity, now, now))
            tokens = min(capacity, tokens + max(0.0, now - updated_at) * rate)
            # Never move a timestamp backwards, or the same interval would refill twice.
            states.append((tokens, max(updated_at, now)))

        if any(tokens < 1 - EPSILON for tokens, _ in states):
            return Consumption(False, tuple(tokens for tokens, _ in states))

        remaining = []
        for bucket, (tokens, updated_at) in zip(buckets, states, strict=True):
            tokens = max(0.0, tokens - 1)
            full_at = updated_at + (bucket.limit.capacity - tokens) / bucket.limit.refill_rate
            self._buckets[bucket.key] = (tokens, updated_at, full_at)
            remaining.append(tokens)
        return Consumption(True, tuple(remaining))

    def _sweep(self, now: float) -> None:
        # A bucket that has refilled completely is equivalent to one that does not exist.
        if now >= self._next_sweep:
            self._buckets = {key: state for key, state in self._buckets.items() if state[2] > now}
            self._next_sweep = now + SWEEP_INTERVAL

    async def aclose(self) -> None:
        self._buckets.clear()
