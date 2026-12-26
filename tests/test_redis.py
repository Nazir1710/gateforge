"""Redis store behavior. Server tests need GATEFORGE_TEST_REDIS_URL; failure tests do not.

CI sets GATEFORGE_REQUIRE_REDIS=1 so that a missing server fails instead of skipping.
"""

import asyncio
import os
import socket
import unittest
import uuid
from unittest.mock import AsyncMock

import httpx
from support import FakeClock, StoreContract, make_key

from gateforge.main import create_app
from gateforge.ratelimit import Bucket, RateLimit, StoreUnavailable

REDIS_URL = os.getenv("GATEFORGE_TEST_REDIS_URL")
REQUIRED = os.getenv("GATEFORGE_REQUIRE_REDIS") == "1"

try:
    from redis.asyncio import Redis

    from gateforge.redis_store import RedisStore
except ImportError:
    if REQUIRED:
        raise
    RedisStore = None

if REQUIRED and not REDIS_URL:
    raise RuntimeError("GATEFORGE_REQUIRE_REDIS needs GATEFORGE_TEST_REDIS_URL")

needs_client = unittest.skipIf(RedisStore is None, "redis package is not installed")
needs_server = unittest.skipUnless(
    RedisStore is not None and REDIS_URL, "set GATEFORGE_TEST_REDIS_URL to run Redis server tests")


class RedisFixture(unittest.IsolatedAsyncioTestCase):
    """A unique key prefix per test, removed afterwards. Nothing else in Redis is touched."""

    async def asyncSetUp(self):
        self.prefix = f"gateforge-test:{uuid.uuid4().hex}:"
        self.redis = Redis.from_url(REDIS_URL)
        self.addAsyncCleanup(self._remove_keys)

    async def _remove_keys(self):
        async for key in self.redis.scan_iter(match=self.prefix + "*"):
            await self.redis.delete(key)
        await self.redis.aclose()

    def new_store(self, **options):
        store = RedisStore(REDIS_URL, prefix=self.prefix, timeout=2, **options)
        self.addAsyncCleanup(store.aclose)
        return store


@needs_server
class RedisStoreContractTests(StoreContract, RedisFixture):
    async def asyncSetUp(self):
        await RedisFixture.asyncSetUp(self)
        await StoreContract.asyncSetUp(self)

    async def make_store(self, clock):
        return self.new_store(clock=clock)


@needs_server
class RedisDistributedTests(RedisFixture):
    async def test_two_stores_share_one_bucket_under_concurrency(self):
        stores = [self.new_store(clock=FakeClock()) for _ in range(2)]
        bucket = Bucket("{client}", RateLimit(20, 1))
        results = await asyncio.gather(*(stores[i % 2].consume([bucket]) for i in range(100)))
        self.assertEqual(sum(result.allowed for result in results), 20)

    async def test_concurrent_service_and_client_buckets_commit_together(self):
        stores = [self.new_store(clock=FakeClock()) for _ in range(2)]
        client = Bucket("{client}", RateLimit(25, 1))
        service = Bucket("{client}:service:demo", RateLimit(7, 1))
        results = await asyncio.gather(*(stores[i % 2].consume([client, service]) for i in range(40)))
        self.assertEqual(sum(result.allowed for result in results), 7)
        self.assertEqual((await stores[0].consume([client])).tokens, (17,))

    async def test_two_gateway_replicas_enforce_one_limit(self):
        api_key, record = make_key()
        clients = []
        for _ in range(2):
            app = create_app(
                {"demo": "http://demo.test"},
                httpx.MockTransport(lambda request: httpx.Response(200, stream=httpx.ByteStream(b""))),
                api_keys=[record], rate_limit=RateLimit(5, 0.1),
                store=self.new_store(clock=FakeClock()),
            )
            await self.enterAsyncContext(app.router.lifespan_context(app))
            clients.append(await self.enterAsyncContext(httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://gateway.test",
                headers={"X-API-Key": api_key},
            )))
        responses = await asyncio.gather(*(clients[i % 2].get("/proxy/demo/x") for i in range(14)))
        self.assertEqual(sorted(r.status_code for r in responses), [200] * 5 + [429] * 9)

    async def test_server_clock_refills_and_keys_expire(self):
        store = self.new_store()
        bucket = Bucket("{client}", RateLimit(1, 2))
        self.assertTrue((await store.consume([bucket])).allowed)
        self.assertFalse((await store.consume([bucket])).allowed)
        ttl = await self.redis.pttl(self.prefix + "{client}")
        self.assertTrue(0 < ttl <= 1500, ttl)  # 500 ms to refill plus the 1 s margin.
        async with asyncio.timeout(3):
            while not (await store.consume([bucket])).allowed:  # A refusal writes nothing.
                await asyncio.sleep(0.02)

    async def test_rejections_do_not_write(self):
        store = self.new_store(clock=FakeClock())
        bucket = Bucket("{client}", RateLimit(1, 1))
        await store.consume([bucket])
        before = await self.redis.hgetall(self.prefix + "{client}")
        await store.consume([bucket])
        self.assertEqual(await self.redis.hgetall(self.prefix + "{client}"), before)

    async def test_script_is_reloaded_after_the_cache_is_lost(self):
        store = self.new_store(clock=FakeClock())
        bucket = Bucket("{client}", RateLimit(2, 1))
        await store.consume([bucket])
        await self.redis.script_flush()  # As after a restart or failover.
        self.assertEqual((await store.consume([bucket])).tokens, (0,))

    async def test_command_error_is_unavailable_not_allowed(self):
        store = self.new_store()
        await self.redis.set(self.prefix + "{client}", "not a hash")
        with self.assertLogs("gateforge.redis_store", "WARNING"), self.assertRaises(StoreUnavailable):
            await store.consume([Bucket("{client}", RateLimit(1, 1))])

    async def test_invalid_bucket_state_leaves_other_bucket_untouched(self):
        store = self.new_store(clock=FakeClock())
        client = Bucket("{client}", RateLimit(2, 1))
        service = Bucket("{client}:service:demo", RateLimit(1, 1))
        await self.redis.hset(self.prefix + service.key, "tokens", "0")
        with self.assertLogs("gateforge.redis_store", "WARNING"), self.assertRaises(StoreUnavailable):
            await store.consume([client, service])
        self.assertFalse(await self.redis.exists(self.prefix + client.key))

    async def test_acl_failure_does_not_consume_or_leave_a_bucket_without_ttl(self):
        from urllib.parse import urlsplit, urlunsplit

        username = f"gateforge-test-{uuid.uuid4().hex}"
        password = uuid.uuid4().hex
        await self.redis.acl_setuser(username, enabled=True, passwords=[f"+{password}"],
                                    keys=[self.prefix + "*"],
                                    commands=["+evalsha", "+script|load", "+hmget", "+hset", "+pexpire"])

        async def delete_user():
            await self.redis.acl_deluser(username)

        self.addAsyncCleanup(delete_user)
        url = urlsplit(REDIS_URL)
        restricted_url = urlunsplit(url._replace(netloc=f"{username}:{password}@{url.netloc.rsplit('@', 1)[-1]}"))
        store = RedisStore(restricted_url, prefix=self.prefix, clock=FakeClock())
        self.addAsyncCleanup(store.aclose)
        self.assertTrue((await store.consume([Bucket("{warmup}", RateLimit(1, 1))])).allowed)
        await self.redis.acl_setuser(username, enabled=True, commands=["-pexpire"])
        with self.assertLogs("gateforge.redis_store", "WARNING"), self.assertRaises(StoreUnavailable):
            await store.consume([Bucket("{client}", RateLimit(2, 1)),
                                 Bucket("{client}:service:demo", RateLimit(1, 1))])
        self.assertFalse(await self.redis.exists(self.prefix + "{client}", self.prefix + "{client}:service:demo"))

    async def test_backward_wall_clock_keeps_consumed_bucket_past_catch_up(self):
        clock = FakeClock()
        store = self.new_store(clock=clock)
        bucket = Bucket("{client}", RateLimit(2, 1))
        await store.consume([bucket])
        clock.advance(-10)
        await store.consume([bucket])
        self.assertGreater(await self.redis.pttl(self.prefix + bucket.key), 12_000)


@needs_client
class RedisFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_url_options_cannot_override_pool_bounds_or_retry_policy(self):
        store = RedisStore("redis://localhost?socket_timeout=99&socket_connect_timeout=99&timeout=99"
                           "&max_connections=99&retry=untrusted&retry_on_timeout=1",
                           timeout=0.2, max_connections=3)
        self.addAsyncCleanup(store.aclose)
        pool = store._redis.connection_pool
        self.assertEqual(pool.max_connections, 3)
        self.assertEqual(pool.timeout, 0.2)
        self.assertEqual(pool.connection_kwargs["socket_timeout"], 0.2)
        self.assertEqual(pool.connection_kwargs["socket_connect_timeout"], 0.2)
        self.assertFalse(pool.connection_kwargs["retry_on_timeout"])

    async def test_malformed_reply_is_treated_as_unavailable(self):
        store = RedisStore("redis://localhost")
        self.addAsyncCleanup(store.aclose)
        for malformed in (None, [1], [1, b"nan"], [0, b"text"], [2, b"0"]):
            with self.subTest(reply=malformed), self.assertLogs("gateforge.redis_store", "WARNING"), self.assertRaises(StoreUnavailable):
                store._script = AsyncMock(return_value=malformed)
                await store.consume([Bucket("{client}", RateLimit(1, 1))])

    async def request_through_gateway(self, redis_url):
        forwarded = []
        api_key, record = make_key()
        store = RedisStore(redis_url, timeout=0.2)
        self.addAsyncCleanup(store.aclose)

        async def upstream(request):
            forwarded.append(request)
            return httpx.Response(200)

        app = create_app({"demo": "http://demo.test"}, httpx.MockTransport(upstream),
                         api_keys=[record], store=store)
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway.test") as client:
                with self.assertLogs("gateforge.redis_store", "WARNING") as logs:
                    async with asyncio.timeout(3):
                        response = await client.get("/proxy/demo/x", headers={"X-API-Key": api_key})
                health = await client.get("/health")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Rate limiter unavailable"})
        self.assertEqual(health.status_code, 200)
        self.assertEqual(forwarded, [])
        return "\n".join(logs.output)

    async def test_refused_connection_fails_closed_without_logging_the_url(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))  # Bound but not listening: connections are refused.
            port = unused.getsockname()[1]
            logs = await self.request_through_gateway(f"redis://:example-password@127.0.0.1:{port}/0")
        self.assertNotIn("example-password", logs)
        self.assertNotIn(str(port), logs)

    async def test_unresponsive_server_fails_closed_within_the_timeout(self):
        hold = asyncio.Event()

        async def silent(reader, writer):
            await hold.wait()
            writer.close()

        server = await asyncio.start_server(silent, "127.0.0.1", 0)
        try:
            await self.request_through_gateway(
                f"redis://127.0.0.1:{server.sockets[0].getsockname()[1]}/0")
        finally:
            hold.set()
            server.close()
            await server.wait_closed()
