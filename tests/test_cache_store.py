"""Both cache stores. Redis cases need GATEFORGE_TEST_REDIS_URL, as in test_redis."""

import asyncio
import socket
import unittest
from unittest.mock import patch

from support import CacheContract, FakeClock, entry
from test_redis import RedisFixture, needs_client, needs_server, REDIS_URL

from gateforge.cache import CacheUnavailable, ResponseCache
from gateforge.cache_policy import CacheConfig
from gateforge.memory_cache import ENTRY_OVERHEAD, MemoryCache

try:
    from gateforge.redis_cache import RedisCache, decode, encode
except ImportError:  # test_redis already fails when the client is required.
    RedisCache = None


class MemoryCacheTests(CacheContract, unittest.IsolatedAsyncioTestCase):
    async def make_cache(self):
        self.clock = FakeClock()
        return MemoryCache(clock=self.clock)

    async def test_entries_expire_at_their_ttl(self):
        await self.store_one(ttl=10)
        self.clock.advance(9.9)
        self.assertIsNotNone(await self.get())
        self.clock.advance(0.1)
        self.assertIsNone(await self.get())
        self.assertEqual((len(self.cache), self.cache.size), (0, 0))

    async def test_least_recently_used_entry_is_evicted_at_the_byte_limit(self):
        one = entry(b"x" * 1000).size + len("demo") + 1 + ENTRY_OVERHEAD
        self.cache = MemoryCache(max_bytes=3 * one, clock=self.clock)
        for key in "abc":
            await self.store_one(key=key, value=entry(b"x" * 1000))
        await self.get(key="a")  # "b" is now the oldest.
        await self.store_one(key="d", value=entry(b"x" * 1000))
        self.assertEqual([await self.get(key=key) is not None for key in "abcd"], [True, False, True, True])
        self.assertEqual((len(self.cache), self.cache.size), (3, 3 * one))

    async def test_size_stays_bounded_and_oversize_entries_are_refused(self):
        self.cache = MemoryCache(max_bytes=5000, clock=self.clock)
        for index in range(100):
            await self.store_one(key=str(index), value=entry(b"x" * 500))
            self.assertLessEqual(self.cache.size, 5000)
        await self.store_one(key="huge", value=entry(b"x" * 6000))
        self.assertIsNone(await self.get(key="huge"))
        self.assertGreater(len(self.cache), 0)  # Refusing it evicted nothing.

    async def test_replacing_an_entry_does_not_double_count(self):
        await self.store_one()
        size = self.cache.size
        await self.store_one()
        self.assertEqual(self.cache.size, size)


@needs_server
class RedisCacheTests(CacheContract, RedisFixture):
    async def asyncSetUp(self):
        await RedisFixture.asyncSetUp(self)
        await CacheContract.asyncSetUp(self)

    async def make_cache(self):
        return self.new_cache()

    def new_cache(self):
        cache = RedisCache(REDIS_URL, prefix=self.prefix, timeout=2)
        self.addAsyncCleanup(cache.aclose)
        return cache

    async def test_url_options_cannot_turn_on_text_decoding(self):
        separator = "&" if "?" in REDIS_URL else "?"
        cache = RedisCache(f"{REDIS_URL}{separator}decode_responses=true", prefix=self.prefix)
        self.addAsyncCleanup(cache.aclose)
        generation, _ = await cache.lookup("demo", "k")
        await cache.put("demo", "k", generation, entry(b"\xff\x00"), 60)
        self.assertEqual((await cache.lookup("demo", "k"))[1].body, b"\xff\x00")

    async def test_entries_expire_at_their_ttl(self):
        await self.store_one(ttl=0.5)
        self.assertIsNotNone(await self.get())
        async with asyncio.timeout(3):
            while await self.get() is not None:  # Redis expires it by its own clock.
                await asyncio.sleep(0.02)

    async def test_replicas_share_entries_and_invalidation(self):
        other = self.new_cache()
        await self.store_one()
        self.assertEqual((await other.lookup("demo", "k"))[1], entry())
        await other.invalidate("demo")
        self.assertIsNone(await self.get())

    async def test_old_redis_fill_cannot_overwrite_a_new_generation_fill(self):
        other = self.new_cache()
        old = await self.store_one()
        await other.invalidate("demo")
        current, _ = await other.lookup("demo", "k")
        self.assertTrue(await other.put("demo", "k", current, entry(b"fresh"), 60))
        self.assertFalse(await self.cache.put("demo", "k", old, entry(b"old"), 60))
        self.assertEqual((await self.get()).body, b"fresh")

    async def test_background_rotation_reaches_a_second_redis_cache_client(self):
        await self.store_one()
        peer = self.new_cache()
        cache = ResponseCache(self.cache, {"demo": (CacheConfig(60), "test")})
        invalidate = self.cache.invalidate
        recovered = False
        repaired = asyncio.Event()

        async def intermittent(service):
            if not recovered:
                raise CacheUnavailable
            await invalidate(service)
            repaired.set()

        with patch.object(self.cache, "invalidate", side_effect=intermittent):
            async with cache.repair_in_background():
                self.assertFalse(await cache.invalidate("demo"))
                self.assertIsNotNone((await peer.lookup("demo", "k"))[1])
                recovered = True
                await asyncio.wait_for(repaired.wait(), 4)
                self.assertIsNone((await peer.lookup("demo", "k"))[1])

    async def test_losing_the_generation_key_cannot_revive_old_entries(self):
        await self.store_one()
        await self.redis.delete(self.prefix + "demo:generation")  # As eviction would.
        self.assertIsNone(await self.get())

    async def test_corrupt_entries_are_misses(self):
        generation = await self.store_one()
        for raw in (b"", b"junk", b"\x00\x00\x00\x02{}", encode("another", entry()), b"\xff" * 40,
                    encode(generation, entry(stored_at=float("nan")))):
            await self.redis.set(self.prefix + "demo:k", raw)
            with self.subTest(raw=raw[:8]):
                self.assertIsNone(await self.get())
        self.assertEqual(decode(generation, encode(generation, entry())), entry())

    async def test_command_errors_are_unavailable(self):
        await self.redis.hset(self.prefix + "demo:generation", "not", "a string")
        with self.assertLogs("gateforge.redis_cache", "WARNING"), self.assertRaises(CacheUnavailable):
            await self.cache.lookup("demo", "k")


@needs_client
class RedisCacheFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_refused_connection_is_unavailable_without_logging_the_url(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            port = unused.getsockname()[1]
            cache = RedisCache(f"redis://:example-password@127.0.0.1:{port}/0")
            self.addAsyncCleanup(cache.aclose)
            for operation in (cache.lookup("demo", "k"), cache.put("demo", "k", "g", entry(), 1),
                              cache.invalidate("demo")):
                with self.assertLogs("gateforge.redis_cache", "WARNING") as logs, \
                        self.assertRaises(CacheUnavailable):
                    await operation
                self.assertNotIn("example-password", "".join(logs.output))
                self.assertNotIn(str(port), "".join(logs.output))

    async def test_unresponsive_server_is_unavailable_within_the_timeout(self):
        hold = asyncio.Event()

        async def silent(reader, writer):
            await hold.wait()
            writer.close()

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        cache = RedisCache(f"redis://127.0.0.1:{server.sockets[0].getsockname()[1]}/0", timeout=0.2)
        try:
            with self.assertLogs("gateforge.redis_cache", "WARNING"):
                async with asyncio.timeout(3):
                    with self.assertRaises(CacheUnavailable):
                        await cache.lookup("demo", "k")
        finally:
            await cache.aclose()
            hold.set()
            server.close()
            await server.wait_closed()
