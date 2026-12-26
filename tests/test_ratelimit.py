import os
import unittest
from unittest.mock import patch

from support import FakeClock, StoreContract

from gateforge.config import (
    DEFAULT_RATE_LIMIT, load_rate_limit, load_service_rate_limits, load_store_settings,
)
from gateforge.memory_store import SWEEP_INTERVAL, MemoryStore
from gateforge.ratelimit import Bucket, RateLimit, RateLimiter
from gateforge.main import create_app


class MemoryStoreTests(StoreContract, unittest.IsolatedAsyncioTestCase):
    async def make_store(self, clock):
        return MemoryStore(clock)

    async def test_fully_refilled_buckets_are_swept(self):
        await self.take(Bucket("quick", RateLimit(1, 1)))
        await self.take(Bucket("slow", RateLimit(1, 0.001)))
        self.clock.advance(SWEEP_INTERVAL)
        await self.take(Bucket("other", RateLimit(1, 1)))
        self.assertEqual(len(self.store), 2)  # "slow" still owes tokens; "quick" does not.
        self.assertFalse((await self.take(Bucket("slow", RateLimit(1, 0.001)))).allowed)


class RateLimiterTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.limiter = RateLimiter(MemoryStore(self.clock), RateLimit(5, 0.5),
                                   {"narrow": RateLimit(2, 0.1)})

    async def test_decision_reports_remaining_reset_and_retry_after(self):
        first = await self.limiter.check("client", "open")
        self.assertEqual(first.headers(), {
            "X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "4", "X-RateLimit-Reset": "2",
        })
        for _ in range(4):
            await self.limiter.check("client", "open")
        rejected = await self.limiter.check("client", "open")
        self.assertFalse(rejected.allowed)
        self.assertEqual(rejected.headers(), {
            "X-RateLimit-Limit": "5", "X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "10",
            "Retry-After": "2",
        })
        # Waiting exactly Retry-After is enough.
        self.clock.advance(rejected.retry_after)
        self.assertTrue((await self.limiter.check("client", "open")).allowed)

    async def test_service_limit_adds_to_client_limit(self):
        self.assertEqual((await self.limiter.check("client", "narrow")).limit, 2)
        await self.limiter.check("client", "narrow")
        rejected = await self.limiter.check("client", "narrow")
        self.assertFalse(rejected.allowed)
        self.assertEqual((rejected.limit, rejected.retry_after), (2, 10))
        # The client still has quota elsewhere, and another client is unaffected.
        self.assertEqual((await self.limiter.check("client", "open")).remaining, 2)
        self.assertTrue((await self.limiter.check("another", "narrow")).allowed)

    async def test_client_limit_covers_all_services(self):
        for _ in range(5):
            self.assertTrue((await self.limiter.check("client", "open")).allowed)
        rejected = await self.limiter.check("client", "narrow")
        self.assertFalse(rejected.allowed)
        self.assertEqual(rejected.limit, 5)


class RateLimitConfigTests(unittest.TestCase):
    def test_defaults_and_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_rate_limit(), DEFAULT_RATE_LIMIT)
            self.assertEqual(load_service_rate_limits({"demo"}), {})
            self.assertEqual(load_store_settings().backend, "memory")
        with patch.dict(os.environ, {
            "GATEFORGE_RATE_LIMIT_CAPACITY": "7", "GATEFORGE_RATE_LIMIT_REFILL_RATE": "0.5",
            "GATEFORGE_SERVICE_RATE_LIMITS": '{"demo":{"capacity":2,"refill_rate":1}}',
        }):
            self.assertEqual(load_rate_limit(), RateLimit(7, 0.5))
            self.assertEqual(load_service_rate_limits({"demo"}), {"demo": RateLimit(2, 1)})

    def test_invalid_default_limits_fail(self):
        for capacity, rate in (("0", "1"), ("-1", "1"), ("1.5", "1"), ("x", "1"), ("10000000", "1"),
                               ("1", "0"), ("1", "-1"), ("1", "nan"), ("1", "inf"), ("1", ""),
                               ("100", "0.001")):
            env = {"GATEFORGE_RATE_LIMIT_CAPACITY": capacity, "GATEFORGE_RATE_LIMIT_REFILL_RATE": rate}
            with self.subTest(capacity=capacity, rate=rate), patch.dict(os.environ, env):
                with self.assertRaisesRegex(ValueError, "Invalid default rate limit"):
                    load_rate_limit()
        for limit in (RateLimit(0, 1), RateLimit(1, float("nan"))):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                create_app(rate_limit=limit)

    def test_invalid_service_limits_fail(self):
        for limits in (
            [], {"typo": {"capacity": 1, "refill_rate": 1}}, {"demo": {"capacity": 1}},
            {"demo": {"capacity": True, "refill_rate": 1}},
            {"demo": {"capacity": 1, "refill_rate": "1"}},
            {"demo": {"capacity": 1, "refill_rate": 1, "extra": 1}},
        ):
            with self.subTest(limits=limits), self.assertRaises(ValueError):
                load_service_rate_limits({"demo"}, limits)

    def test_store_settings(self):
        env = {"GATEFORGE_RATE_LIMIT_BACKEND": "redis",
               "GATEFORGE_REDIS_URL": "redis://:example-password@cache.test:6379/0"}
        with patch.dict(os.environ, env):
            settings = load_store_settings()
            self.assertEqual(settings.backend, "redis")
            self.assertNotIn("example-password", repr(settings))
        for url in ("", "http://cache.test", "redis://", "redis:///0", "redis://cache.test:0",
                    "redis://cache.test/0#fragment", "unix://cache.test/path",
                    "redis://:example-password@cache.test:port"):
            with self.subTest(url=url), patch.dict(os.environ, {**env, "GATEFORGE_REDIS_URL": url}):
                with self.assertRaisesRegex(ValueError, "GATEFORGE_REDIS_URL") as error:
                    load_store_settings()
                self.assertNotIn("example-password", str(error.exception))
        with patch.dict(os.environ, {"GATEFORGE_RATE_LIMIT_BACKEND": "rediss"}):
            with self.assertRaisesRegex(ValueError, "BACKEND"):
                load_store_settings()
