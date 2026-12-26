"""Shared fixtures. Keys are generated per run, so no credential lives in the repository."""

import asyncio

from gateforge.auth import generate_key, hash_key
from gateforge.cache import CacheEntry
from gateforge.ratelimit import Bucket, RateLimit

# High enough that tests about other behavior never meet the limiter.
UNLIMITED = RateLimit(capacity=10_000, refill_rate=10_000)


def make_key(client: str = "tester", services: tuple[str, ...] = ("*",), **fields) -> tuple[str, dict]:
    key_id, api_key = generate_key()
    record = {"id": key_id, "client": client, "hash": f"sha256:{hash_key(api_key).hex()}",
              "services": list(services), **fields}
    return api_key, record


class FakeClock:
    def __init__(self, now: float = 1_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class StoreContract:
    """Token bucket behavior every store must share.

    The refill arithmetic exists twice (Python and Lua), so both run these cases.
    Mix in with IsolatedAsyncioTestCase and provide make_store(clock).
    """

    async def asyncSetUp(self):
        self.clock = FakeClock()
        self.store = await self.make_store(self.clock)

    async def take(self, *buckets):
        return await self.store.consume(list(buckets))

    async def test_burst_up_to_capacity_then_reject(self):
        bucket = Bucket("a", RateLimit(3, 1))
        results = [await self.take(bucket) for _ in range(5)]
        self.assertEqual([r.allowed for r in results], [True, True, True, False, False])
        self.assertEqual([r.tokens[0] for r in results], [2, 1, 0, 0, 0])

    async def test_partial_refill_accumulates_into_a_whole_token(self):
        bucket = Bucket("a", RateLimit(1, 1))
        self.assertTrue((await self.take(bucket)).allowed)
        for _ in range(9):
            self.clock.advance(0.1)
            self.assertFalse((await self.take(bucket)).allowed)
        self.clock.advance(0.1)
        self.assertTrue((await self.take(bucket)).allowed)
        self.assertFalse((await self.take(bucket)).allowed)

    async def test_fractional_rate(self):
        bucket = Bucket("a", RateLimit(1, 0.25))
        await self.take(bucket)
        self.clock.advance(3.9)
        rejected = await self.take(bucket)
        self.assertFalse(rejected.allowed)
        self.assertAlmostEqual(rejected.tokens[0], 0.975)
        self.clock.advance(0.1)
        self.assertTrue((await self.take(bucket)).allowed)

    async def test_refill_never_exceeds_capacity(self):
        bucket = Bucket("a", RateLimit(2, 10))
        await self.take(bucket)
        self.clock.advance(3600)
        results = [await self.take(bucket) for _ in range(3)]
        self.assertEqual([r.allowed for r in results], [True, True, False])

    async def test_clock_moving_backwards_grants_nothing(self):
        bucket = Bucket("a", RateLimit(2, 1))
        await self.take(bucket)
        self.clock.advance(-100)
        self.assertEqual((await self.take(bucket)).tokens, (0,))
        self.assertFalse((await self.take(bucket)).allowed)
        # Returning to the original time must not count the same interval again.
        self.clock.advance(100)
        self.assertFalse((await self.take(bucket)).allowed)

    async def test_buckets_are_isolated(self):
        first, second = Bucket("a", RateLimit(1, 1)), Bucket("b", RateLimit(1, 1))
        self.assertTrue((await self.take(first)).allowed)
        self.assertFalse((await self.take(first)).allowed)
        self.assertTrue((await self.take(second)).allowed)

    async def test_multiple_buckets_are_all_or_nothing(self):
        wide, narrow = Bucket("a", RateLimit(5, 1)), Bucket("a:narrow", RateLimit(1, 1))
        self.assertTrue((await self.take(wide, narrow)).allowed)
        rejected = await self.take(wide, narrow)
        self.assertFalse(rejected.allowed)
        self.assertEqual(rejected.tokens, (4, 0))
        # The rejection charged the wide bucket nothing.
        self.assertEqual((await self.take(wide)).tokens, (3,))

    async def test_concurrent_requests_cannot_overspend(self):
        bucket = Bucket("a", RateLimit(10, 1))
        results = await asyncio.gather(*(self.take(bucket) for _ in range(100)))
        self.assertEqual(sum(r.allowed for r in results), 10)

    async def test_reduced_capacity_applies_to_stored_tokens(self):
        await self.take(Bucket("a", RateLimit(10, 1)))
        self.assertEqual((await self.take(Bucket("a", RateLimit(2, 1)))).tokens, (1,))


def entry(body: bytes = b"body", stored_at: float = 1_000_000.0) -> CacheEntry:
    return CacheEntry(200, ((b"content-type", b"text/plain"), (b"x-a", b"\xe9")), body, stored_at, 3)


class CacheContract:
    """Behavior both cache stores must share. Provide make_cache()."""

    async def asyncSetUp(self):
        self.cache = await self.make_cache()

    async def store_one(self, service="demo", key="k", value=None, ttl=60):
        generation, _ = await self.cache.lookup(service, key)
        await self.cache.put(service, key, generation, value or entry(), ttl)
        return generation

    async def get(self, service="demo", key="k"):
        return (await self.cache.lookup(service, key))[1]

    async def test_round_trip_preserves_bytes(self):
        self.assertIsNone(await self.get())
        await self.store_one(value=entry(b"\x00\xff" * 10))
        self.assertEqual(await self.get(), entry(b"\x00\xff" * 10))
        self.assertIsNone(await self.get(key="other"))
        self.assertIsNone(await self.get(service="other"))

    async def test_invalidation_is_per_service(self):
        await self.store_one("demo")
        await self.store_one("catalog")
        await self.cache.invalidate("demo")
        self.assertIsNone(await self.get("demo"))
        self.assertIsNotNone(await self.get("catalog"))

    async def test_a_write_begun_before_invalidation_is_never_readable(self):
        generation, _ = await self.cache.lookup("demo", "k")
        await self.cache.invalidate("demo")
        await self.cache.put("demo", "k", generation, entry(), 60)
        self.assertIsNone(await self.get())

    async def test_concurrent_writers_leave_one_whole_entry(self):
        bodies = [bytes([index]) * 2000 for index in range(20)]
        await asyncio.gather(*(self.store_one(value=entry(body)) for body in bodies))
        self.assertIn((await self.get()).body, bodies)
