"""Byte-bounded, process-local LRU cache with per-entry expiry."""

import secrets
import time
from collections import OrderedDict
from collections.abc import Callable

from gateforge.cache import CacheEntry

DEFAULT_MAX_BYTES = 32 * 1024 * 1024
# A rough charge for the objects around each entry, so tiny entries cannot grow without bound.
ENTRY_OVERHEAD = 512


class MemoryCache:
    """No method awaits, so each one is atomic on its event loop. Not thread safe."""

    def __init__(self, max_bytes: int = DEFAULT_MAX_BYTES, clock: Callable[[], float] = time.monotonic):
        self.max_bytes = max_bytes
        self.size = 0
        self._clock = clock
        self._generations: dict[str, str] = {}
        # (service, key) -> (entry, expires_at, charged size), least recently used first.
        self._entries: OrderedDict[tuple[str, str], tuple[CacheEntry, float, int]] = OrderedDict()

    def __len__(self) -> int:
        return len(self._entries)

    def _generation(self, service: str) -> str:
        return self._generations.setdefault(service, secrets.token_hex(8))

    async def lookup(self, service: str, key: str) -> tuple[str, CacheEntry | None]:
        generation = self._generation(service)
        item = self._entries.get((service, key))
        if item is None:
            return generation, None
        entry, expires_at, _ = item
        if self._clock() >= expires_at:
            self._remove((service, key))
            return generation, None
        self._entries.move_to_end((service, key))
        return generation, entry

    async def put(self, service: str, key: str, generation: str, entry: CacheEntry, ttl: float) -> bool:
        size = entry.size + len(service) + len(key) + ENTRY_OVERHEAD
        if generation != self._generation(service) or size > self.max_bytes:
            return False
        self._remove((service, key))
        self._entries[service, key] = (entry, self._clock() + ttl, size)
        self.size += size
        while self.size > self.max_bytes:
            self._remove(next(iter(self._entries)))
        return True

    async def invalidate(self, service: str) -> None:
        self._generations[service] = secrets.token_hex(8)
        for key in [key for key in self._entries if key[0] == service]:
            self._remove(key)

    def _remove(self, key: tuple[str, str]) -> None:
        item = self._entries.pop(key, None)
        if item is not None:
            self.size -= item[2]

    async def aclose(self) -> None:
        self._entries.clear()
        self.size = 0
