"""Cache-aside coordination: keys, hits, request coalescing, invalidation and counters."""

import asyncio
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from typing import NamedTuple, Protocol

from fastapi import Response

from gateforge.cache_policy import (
    CACHE_DIRECTIVE_HEADERS, CLIENT_SCOPE, CacheConfig, RequestPolicy, cache_key, request_policy,
)
from gateforge.observability import REQUEST_ID

STATUS_HEADER = "x-gateforge-cache"
# Recomputed or added per response, so never stored.
UNSTORED_HEADERS = {b"age", REQUEST_ID, STATUS_HEADER.encode()}


class CacheUnavailable(Exception):
    """The store cannot answer. Callers carry on without the cache."""


@dataclass(frozen=True)
class CacheEntry:
    status: int
    headers: tuple[tuple[bytes, bytes], ...]
    body: bytes
    stored_at: float
    initial_age: int = 0

    @property
    def size(self) -> int:
        return len(self.body) + sum(len(key) + len(value) for key, value in self.headers)


class CacheStore(Protocol):
    async def lookup(self, service: str, key: str) -> tuple[str, CacheEntry | None]:
        """Return the service's current generation and any live entry from that generation."""

    async def put(self, service: str, key: str, generation: str, entry: CacheEntry, ttl: float) -> bool:
        """Store unless the generation has moved on. A stale write is never readable."""

    async def invalidate(self, service: str) -> None:
        """Start a new generation, making every earlier entry unreadable."""

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class CachePlan:
    service: str
    key: str
    config: CacheConfig
    policy: RequestPolicy
    headers: list[tuple[bytes, bytes]]  # What to forward: exactly what the key covers.


@dataclass(frozen=True)
class Lookup:
    generation: str
    entry: CacheEntry | None
    revision: int


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    bypasses: int = 0
    stores: int = 0
    coalesced: int = 0
    errors: int = 0


class Cacheable(NamedTuple):
    entry: CacheEntry
    lifetime: float  # Seconds the store may keep it.


class Fetched(NamedTuple):
    """One upstream reply, and what may be stored from it."""

    response: Response
    cacheable: Cacheable | None = None


Fetch = Callable[[], Awaitable[Fetched]]


class ResponseCache:
    """Counters and in-flight requests are per worker; entries live wherever the store does."""

    def __init__(self, store: CacheStore | None, services: Mapping[str, tuple[CacheConfig, str]],
                 clock: Callable[[], float] = time.time):
        self._store = store
        self._services = dict(services)  # name -> (config, fingerprint of its upstreams)
        self._clock = clock
        self._flights: dict[tuple[str, str, str], asyncio.Future] = {}
        # Services whose invalidation failed and must succeed before the next read.
        self._dirty: set[str] = set()
        self._changed = asyncio.Event()
        self._revisions = dict.fromkeys(self._services, 0)
        self._repairs = {name: asyncio.Lock() for name in self._services}
        self.stats = {name: CacheStats() for name in self._services}

    def enabled(self, service: str) -> bool:
        return service in self._services

    def now(self) -> float:
        return self._clock()

    def plan(self, service: str, *, client: str, method: str, path: str, query: bytes,
             headers: list[tuple[bytes, bytes]], forwarded: list[tuple[bytes, bytes]]) -> CachePlan | None:
        """``headers`` are the caller's; ``forwarded`` are what the upstream would receive."""
        config, fingerprint = self._services[service]
        policy = request_policy(method, headers, config.credential_headers)
        if policy is None:
            self.stats[service].bypasses += 1
            return None
        forwarded = [(key, value) for key, value in forwarded if key not in CACHE_DIRECTIVE_HEADERS]
        key = cache_key(client=client if config.scope == CLIENT_SCOPE else None, service=service,
                        fingerprint=fingerprint, method=method, path=path, query=query, headers=forwarded)
        return CachePlan(service, key, config, policy, forwarded)

    async def lookup(self, plan: CachePlan) -> Lookup | None:
        """None means the store is unavailable and this request goes around the cache."""
        stats = self.stats[plan.service]
        if plan.service in self._dirty:
            if self._repairs[plan.service].locked() or not await self._repair(plan.service):
                stats.bypasses += 1
                return None
        revision = self._revisions[plan.service]
        try:
            generation, entry = await self._store.lookup(plan.service, plan.key)
        except CacheUnavailable:
            stats.errors += 1
            stats.bypasses += 1
            return None
        if not self._current(plan.service, revision):
            stats.bypasses += 1
            return None
        if not plan.policy.lookup:
            entry = None
        elif entry is not None and plan.policy.max_age is not None and self._age(entry) > plan.policy.max_age:
            entry = None
        if entry is None:
            stats.misses += 1
        else:
            stats.hits += 1
        return Lookup(generation, entry, revision)

    def _current(self, service: str, revision: int) -> bool:
        return service not in self._dirty and revision == self._revisions[service]

    def _age(self, entry: CacheEntry) -> int:
        return entry.initial_age + max(0, int(self._clock() - entry.stored_at))

    def respond(self, entry: CacheEntry) -> Response:
        response = Response(entry.body, status_code=entry.status)
        response.raw_headers = [*entry.headers, (b"age", str(self._age(entry)).encode()),
                                (STATUS_HEADER.encode(), b"HIT")]
        return response

    def entry_from(self, response: Response, age: int) -> CacheEntry:
        headers = tuple((key, value) for key, value in response.raw_headers
                        if key.lower() not in UNSTORED_HEADERS and not key.lower().startswith(b"x-ratelimit-"))
        return CacheEntry(response.status_code, headers, bytes(response.body), self._clock(), age)

    async def fetch(self, plan: CachePlan, lookup: Lookup, fetch: Fetch) -> Response:
        response, _ = await self._fetch_and_store(plan, lookup, fetch)
        return response

    async def _fetch_and_store(self, plan: CachePlan, lookup: Lookup,
                               fetch: Fetch) -> tuple[Response, CacheEntry | None]:
        response, cacheable = await fetch()
        if cacheable is None:
            return response, None
        entry, lifetime = cacheable
        if entry.size > plan.config.max_entry_bytes or not self._current(plan.service, lookup.revision):
            return response, None
        try:
            if await self._store.put(plan.service, plan.key, lookup.generation, entry, lifetime) is False:
                return response, None
            self.stats[plan.service].stores += 1
        except CacheUnavailable:
            self.stats[plan.service].errors += 1
            return response, None
        return response, entry if self._current(plan.service, lookup.revision) else None

    async def coalesce(self, plan: CachePlan, lookup: Lookup, fetch: Fetch) -> Response:
        """Let one of several identical misses ask the upstream while the others wait.

        Waiters only ever receive a response that was eligible for storing under this key.
        Otherwise each fetches for itself. The caller's deadline bounds the wait.
        """
        flight = (plan.service, plan.key, lookup.generation)
        pending = self._flights.get(flight)
        if pending is not None:
            # Shielded: one waiter giving up must not cancel the result for the rest.
            entry = await asyncio.shield(pending)
            if entry is not None and self._current(plan.service, lookup.revision):
                self.stats[plan.service].coalesced += 1
                return self.respond(entry)
            return await self.fetch(plan, lookup, fetch)

        pending = asyncio.get_running_loop().create_future()
        self._flights[flight] = pending
        entry = None
        try:
            response, entry = await self._fetch_and_store(plan, lookup, fetch)
            return response
        finally:
            del self._flights[flight]
            pending.set_result(entry)

    async def invalidate(self, service: str) -> bool:
        self._revisions[service] += 1
        self._dirty.add(service)
        self._changed.set()
        return await self._repair(service)

    async def _repair(self, service: str) -> bool:
        async with self._repairs[service]:
            if service not in self._dirty:
                return True
            revision = self._revisions[service]
            try:
                await self._store.invalidate(service)
            except CacheUnavailable:
                self.stats[service].errors += 1
                return False
            if revision != self._revisions[service]:
                return False  # A newer write still needs its own rotation.
            self._dirty.discard(service)
            return True

    async def _retry_invalidations(self) -> None:
        while True:
            await self._changed.wait()
            await asyncio.sleep(1)
            for service in tuple(self._dirty):
                await self._repair(service)
            if not self._dirty:
                self._changed.clear()

    @asynccontextmanager
    async def repair_in_background(self):
        task = asyncio.create_task(self._retry_invalidations(), name="gateforge-cache-repair")
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
