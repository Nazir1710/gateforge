"""Response caching through the HTTP interface."""

import asyncio
import os
import socket
import unittest
import uuid
from unittest.mock import patch

import httpx
from support import UNLIMITED, FakeClock, make_key
from test_redis import REDIS_URL, RedisFixture, needs_server

from gateforge.main import create_app
from gateforge.memory_cache import MemoryCache
from gateforge.memory_store import MemoryStore
from gateforge.ratelimit import RateLimit

try:
    from gateforge.redis_cache import RedisCache
except ImportError:
    RedisCache = None

PATH = "/proxy/demo/items?page=1"
STATUS = "x-gateforge-cache"


class CacheTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock()
        self.requests = []
        self.status = 200
        self.reply_headers = []
        self.release = None  # An Event here holds upstream replies.
        self.failure = None

    async def upstream(self, request):
        self.requests.append(request)
        number = len(self.requests)
        if self.release is not None:
            await self.release.wait()
        if self.failure is not None:
            failure, self.failure = self.failure, None
            raise failure("injected")
        status = self.status if request.method == "GET" else int(request.url.params.get("status", 200))
        return httpx.Response(status, stream=httpx.ByteStream(f"reply {number}".encode()),
                              headers=self.reply_headers)

    async def start(self, cache=None, *, clients=("one",), **options):
        records, keys = [], []
        for client in clients:
            key, record = make_key(client, ("demo", "plain", "other"))
            records.append(record)
            keys.append(key)
        admin_key, admin = make_key("ops", (), admin=True)
        options.setdefault("rate_limit", UNLIMITED)
        service = {"instances": ["http://a.test"], "health_check": None,
                   "cache": {"ttl": 60, **(cache or {})}}
        self.app = create_app({"demo": service, "other": service, "plain": "http://plain.test"},
                              httpx.MockTransport(self.upstream), api_keys=[*records, admin],
                              clock=self.clock, monotonic=self.clock, **options)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.admin = {"X-API-Key": admin_key}
        made = [await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test",
            headers={"X-API-Key": key},
        )) for key in keys]
        return made[0] if len(made) == 1 else made

    def stats(self, service="demo"):
        return vars(self.app.state.cache.stats[service])

    async def wait_until(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(0.01)

    async def wait_for_requests(self, count):
        await self.wait_until(lambda: len(self.requests) >= count)


class HitAndMissTests(CacheTestCase):
    async def test_miss_then_hit_until_the_ttl_expires(self):
        client = await self.start()
        self.reply_headers = [("Content-Type", "text/custom"), ("X-Demo", "kept")]
        first = await client.get(PATH)
        self.assertEqual((first.headers[STATUS], first.text), ("MISS", "reply 1"))
        self.assertNotIn("age", first.headers)
        self.clock.advance(59)
        hit = await client.get(PATH)
        self.assertEqual((hit.headers[STATUS], hit.text, hit.headers["age"]), ("HIT", "reply 1", "59"))
        self.assertEqual((hit.headers["content-type"], hit.headers["x-demo"]), ("text/custom", "kept"))
        self.assertEqual(hit.headers["content-length"], "7")
        self.clock.advance(1)
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")
        self.assertEqual(len(self.requests), 2)
        self.assertEqual(self.stats(), {"hits": 1, "misses": 2, "bypasses": 0, "stores": 2,
                                        "coalesced": 0, "errors": 0})

    async def test_caching_is_opt_in_per_service(self):
        client = await self.start()
        for _ in range(2):
            self.assertNotIn(STATUS, (await client.get("/proxy/plain/items")).headers)
        self.assertEqual(len(self.requests), 2)

    async def test_query_path_and_headers_separate_entries(self):
        client = await self.start()
        for url, headers in ((PATH, {}), ("/proxy/demo/items?page=2", {}), ("/proxy/demo/item?page=1", {}),
                             (PATH, {"Accept": "text/csv"}), (PATH, {"X-Tenant": "7"}),
                             ("/proxy/other/items?page=1", {})):
            with self.subTest(url=url, headers=headers):
                self.assertEqual((await client.get(url, headers=headers)).headers[STATUS], "MISS")
                self.assertEqual((await client.get(url, headers=headers)).headers[STATUS], "HIT")
        self.assertEqual(len(self.requests), 6)

    async def test_uncacheable_responses_are_never_replayed(self):
        client = await self.start()
        for headers in ([("Set-Cookie", "session=1")], [("Cache-Control", "private")],
                        [("Cache-Control", "no-store")], [("Vary", "*")]):
            self.reply_headers = headers
            with self.subTest(headers=headers):
                first = await client.get(PATH)
                client.cookies.clear()  # Or the next request would bypass for carrying one.
                second = await client.get(PATH)
                client.cookies.clear()
                self.assertEqual(second.headers[STATUS], "MISS")
                self.assertNotEqual(first.text, second.text)
        self.reply_headers, self.status = [], 404
        await client.get(PATH)
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")
        self.assertEqual(self.stats()["stores"], 0)

    async def test_oversize_entry_is_served_but_not_stored(self):
        client = await self.start({"max_entry_bytes": 10})
        self.assertEqual((await client.get(PATH)).status_code, 200)
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")

    async def test_request_directives(self):
        client = await self.start()
        await client.get(PATH)
        for number, headers in enumerate(({"Cache-Control": "no-cache"}, {"Pragma": "no-cache"}), 2):
            refreshed = await client.get(PATH, headers=headers)
            self.assertEqual((refreshed.headers[STATUS], refreshed.text), ("MISS", f"reply {number}"))
            # The fresh reply replaced the entry that ordinary requests read.
            later = await client.get(PATH)
            self.assertEqual((later.headers[STATUS], later.text), ("HIT", f"reply {number}"))
        for headers in ({"Cache-Control": "no-store"}, {"Authorization": "Bearer user"},
                        {"Cookie": "session=1"}, {"If-None-Match": '"v1"'}, {"Range": "bytes=0-1"}):
            with self.subTest(headers=headers):
                for _ in range(2):
                    self.assertEqual((await client.get(PATH, headers=headers)).headers[STATUS], "BYPASS")
        self.assertEqual(len(self.requests), 13)

    async def test_max_age_limits_the_age_a_caller_accepts(self):
        client = await self.start()
        await client.get(PATH)
        self.clock.advance(20)
        accepts = await client.get(PATH, headers={"Cache-Control": "max-age=30"})
        self.assertEqual((accepts.headers[STATUS], accepts.text), ("HIT", "reply 1"))
        refuses = await client.get(PATH, headers={"Cache-Control": "max-age=10"})
        self.assertEqual((refuses.headers[STATUS], refuses.text), ("MISS", "reply 2"))

    async def test_directives_are_consumed_only_on_cacheable_requests(self):
        client = await self.start()
        await client.get(PATH, headers={"Cache-Control": "max-age=5", "Pragma": "x", "X-Keep": "1"})
        cacheable = self.requests[-1].headers
        self.assertEqual((cacheable.get("cache-control"), cacheable.get("pragma"), cacheable["x-keep"]),
                         (None, None, "1"))
        for url, headers in ((PATH, {"Cache-Control": "no-cache", "Cookie": "u=1"}),
                             ("/proxy/plain/x", {"Cache-Control": "no-cache"})):
            client.cookies.clear()
            await client.get(url, headers=headers)
            self.assertEqual(self.requests[-1].headers["cache-control"], "no-cache")

    async def test_request_directive_contract(self):
        """For each request: the status, what the upstream sees, and whether the reply was stored."""
        client = await self.start()
        cases = [  # header, value, X-GateForge-Cache, forwarded to the upstream, stored
            ("Cache-Control", "max-age=3600", "HIT", None, False),
            ("Cache-Control", "no-cache", "MISS", False, True),
            ("Cache-Control", "max-age=0", "MISS", False, True),
            ("Cache-Control", "only-if-cached", "MISS", False, True),
            ("Cache-Control", "min-fresh=10", "MISS", False, True),
            ("Cache-Control", "max-stale=10", "MISS", False, True),
            ("Cache-Control", "no-transform", "MISS", False, True),
            ("Cache-Control", "x-extension=1", "MISS", False, True),
            ("Cache-Control", "max-age=oops", "MISS", False, True),
            ("Pragma", "no-cache", "MISS", False, True),
            ("Pragma", "something-else", "HIT", None, False),
            ("Cache-Control", "no-store", "BYPASS", True, False),
            ("Cache-Control", "no-store;x", "BYPASS", True, False),
            ("Cache-Control", "ext=1 no-store", "BYPASS", True, False),
        ]
        for number, (name, value, status, forwarded, stored) in enumerate(cases):
            with self.subTest(name=name, value=value):
                url = f"/proxy/demo/case-{number}"
                primed = await client.get(url)
                self.clock.advance(1)
                sent = len(self.requests)
                reply = await client.get(url, headers={name: value})
                self.assertEqual(reply.headers[STATUS], status)
                if forwarded is None:  # Served from the cache.
                    self.assertEqual(len(self.requests), sent)
                else:
                    self.assertEqual(self.requests[-1].headers.get(name), value if forwarded else None)
                later = await client.get(url)
                self.assertEqual(later.headers[STATUS], "HIT")
                self.assertEqual(later.text, reply.text if stored else primed.text)

    async def test_head_and_body_carrying_get_are_not_cached(self):
        client = await self.start()
        await client.get(PATH)
        self.assertEqual((await client.head(PATH)).headers[STATUS], "BYPASS")
        response = await client.request("GET", PATH, content=b"filter")
        self.assertEqual(response.headers[STATUS], "BYPASS")
        self.assertEqual(self.requests[-1].content, b"filter")

    async def test_upstream_cannot_spoof_the_status_header(self):
        client = await self.start()
        self.reply_headers = [("X-GateForge-Cache", "HIT"), ("Cache-Control", "private")]
        response = await client.get(PATH)
        self.assertEqual(response.headers.get_list(STATUS), ["MISS"])

    async def test_hit_is_served_while_the_instance_is_unavailable(self):
        client = await self.start()
        await client.get(PATH)
        self.app.state.backend_pools["demo"].backends[0].healthy = False
        self.assertEqual((await client.get(PATH)).headers[STATUS], "HIT")
        self.assertEqual((await client.get("/proxy/demo/uncached")).status_code, 503)


class IsolationTests(CacheTestCase):
    async def test_default_and_configured_credential_headers_bypass_even_shared_cache(self):
        client = await self.start({"scope": "shared", "credential_headers": ["X-Catalog-Credential"]})
        await client.get(PATH)
        for header in ("x-catalog-credential", "X-Auth-Token", "X-Client-Secret"):
            for _ in range(2):
                response = await client.get(PATH, headers={header: "same-credential"})
                self.assertEqual(response.headers[STATUS], "BYPASS")
                self.assertEqual(self.requests[-1].headers[header], "same-credential")
        self.assertEqual(self.stats()["stores"], 1)
        self.assertEqual(self.stats()["bypasses"], 6)
        self.assertEqual((await client.get(PATH)).text, "reply 1")

    async def test_client_scope_never_shares_between_clients(self):
        one, two = await self.start(clients=("one", "two"))
        first = await one.get(PATH)
        other = await two.get(PATH)
        self.assertEqual((first.text, other.text, other.headers[STATUS]), ("reply 1", "reply 2", "MISS"))
        self.assertEqual((await two.get(PATH)).text, "reply 2")
        self.assertEqual((await one.get(PATH)).text, "reply 1")

    async def test_keys_of_one_client_share_its_entries(self):
        first, second = await self.start(clients=("one", "one"))
        await first.get(PATH)
        self.assertEqual((await second.get(PATH)).headers[STATUS], "HIT")

    async def test_shared_scope_is_an_explicit_choice(self):
        one, two = await self.start({"scope": "shared"}, clients=("one", "two"))
        await one.get(PATH)
        self.assertEqual((await two.get(PATH)).headers[STATUS], "HIT")
        # Even when shared, credentials keep a request out of the cache.
        self.assertEqual((await two.get(PATH, headers={"Cookie": "u=2"})).headers[STATUS], "BYPASS")

    async def test_authentication_and_authorization_precede_lookup(self):
        client = await self.start({"scope": "shared"})
        await client.get(PATH)
        stranger, record = make_key("stranger", ("plain",))
        self.assertEqual((await client.get(PATH, headers={"X-API-Key": "wrong"})).status_code, 401)
        self.assertEqual((await client.get(PATH, headers=self.admin)).status_code, 403)
        self.assertEqual(self.stats()["hits"], 0)
        self.assertEqual(len(self.requests), 1)

    async def test_cache_hits_are_rate_limited(self):
        client = await self.start(store=MemoryStore(FakeClock()), rate_limit=RateLimit(3, 1))
        responses = [await client.get(PATH) for _ in range(4)]
        self.assertEqual([r.status_code for r in responses], [200, 200, 200, 429])
        self.assertEqual([r.headers["x-ratelimit-remaining"] for r in responses[:3]], ["2", "1", "0"])
        self.assertEqual(len(self.requests), 1)

    async def test_stored_replies_carry_no_stale_quota_headers(self):
        client = await self.start(store=MemoryStore(FakeClock()), rate_limit=RateLimit(5, 1))
        self.reply_headers = [("X-RateLimit-Remaining", "999")]
        await client.get(PATH)
        hit = await client.get(PATH)
        self.assertEqual(hit.headers.get_list("x-ratelimit-remaining"), ["3"])


class StampedeTests(CacheTestCase):
    async def concurrent(self, client, count=8, *, expect):
        self.release = asyncio.Event()
        tasks = [asyncio.create_task(client.get(PATH)) for _ in range(count)]
        # A request joins the flight in the same step that counts its miss, so once all are
        # counted each one is either waiting or has its own upstream request on the way.
        await self.wait_until(lambda: self.stats()["misses"] == count)
        await self.wait_for_requests(expect)
        arrived = len(self.requests)
        self.release.set()
        return arrived, await asyncio.gather(*tasks)

    async def test_identical_misses_make_one_upstream_request(self):
        client = await self.start()
        arrived, responses = await self.concurrent(client, expect=1)
        self.assertEqual((arrived, len(self.requests)), (1, 1))
        self.assertEqual({r.text for r in responses}, {"reply 1"})
        self.assertEqual(sorted(r.headers[STATUS] for r in responses), ["HIT"] * 7 + ["MISS"])
        self.assertEqual(self.stats()["coalesced"], 7)

    async def test_uncacheable_reply_is_not_handed_to_waiters(self):
        client = await self.start()
        self.reply_headers = [("Cache-Control", "private")]
        arrived, responses = await self.concurrent(client, expect=1)
        self.assertEqual((arrived, len(self.requests)), (1, 8))
        self.assertEqual(len({r.text for r in responses}), 8)

    async def test_different_clients_do_not_wait_on_each_other(self):
        one, two = await self.start(clients=("one", "two"))
        self.release = asyncio.Event()
        tasks = [asyncio.create_task(client.get(PATH)) for client in (one, two)]
        await self.wait_for_requests(2)
        self.release.set()
        self.assertNotEqual(*[r.text for r in await asyncio.gather(*tasks)])

    async def test_waiters_fetch_for_themselves_after_a_failed_leader(self):
        client = await self.start()
        self.failure = httpx.ReadError
        _, responses = await self.concurrent(client, expect=1)
        self.assertEqual(sorted(r.status_code for r in responses), [200] * 7 + [502])
        self.assertEqual(len(self.requests), 8)  # One attempt per incoming request.

    async def test_cancelled_leader_and_waiter_do_not_strand_the_others(self):
        client = await self.start()
        self.release = asyncio.Event()
        leader = asyncio.create_task(client.get(PATH))
        await self.wait_for_requests(1)
        quitter, patient = (asyncio.create_task(client.get(PATH)) for _ in range(2))
        await self.wait_until(lambda: self.stats()["misses"] == 3)  # Both are now waiting.
        quitter.cancel()
        await asyncio.wait([quitter])
        self.assertFalse(patient.done())
        leader.cancel()
        await self.wait_for_requests(2)
        self.release.set()
        async with asyncio.timeout(3):
            self.assertEqual((await patient).status_code, 200)
        await asyncio.gather(leader, quitter, return_exceptions=True)
        self.assertEqual(self.app.state.cache._flights, {})

    async def test_waiting_counts_against_the_upstream_deadline(self):
        client = await self.start()
        self.release = asyncio.Event()
        with patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.2):
            async with asyncio.timeout(2):
                responses = await asyncio.gather(*(client.get(PATH) for _ in range(3)))
        self.assertEqual([r.status_code for r in responses], [504] * 3)
        self.assertEqual(self.app.state.cache._flights, {})


class InvalidationTests(CacheTestCase):
    async def test_successful_write_invalidates_every_client_of_that_service(self):
        one, two = await self.start(clients=("one", "two"))
        await one.get(PATH)
        await two.get(PATH)
        await one.get("/proxy/other/items")
        self.assertEqual((await one.post("/proxy/demo/unrelated")).headers[STATUS], "BYPASS")
        self.assertEqual((await one.get(PATH)).headers[STATUS], "MISS")
        self.assertEqual((await two.get(PATH)).headers[STATUS], "MISS")
        self.assertEqual((await one.get("/proxy/other/items")).headers[STATUS], "HIT")

    async def test_which_write_outcomes_invalidate(self):
        client = await self.start()
        for suffix, failure, invalidates in (
            ("?status=201", None, True), ("?status=204", None, True), ("?status=303", None, True),
            ("?status=500", None, True), ("?status=503", None, True), ("", httpx.ReadTimeout, True),
            ("", httpx.ReadError, True), ("?status=400", None, True), ("?status=422", None, True),
            ("", httpx.ConnectError, False), ("", httpx.ConnectTimeout, False),
        ):
            with self.subTest(suffix=suffix, failure=failure):
                await client.get(PATH)
                self.failure = failure
                await client.put("/proxy/demo/item" + suffix)
                after = (await client.get(PATH)).headers[STATUS]
                self.assertEqual(after, "MISS" if invalidates else "HIT")

    async def test_a_read_overlapping_a_write_cannot_restore_old_data(self):
        client = await self.start()
        self.release = asyncio.Event()
        stale = asyncio.create_task(client.get(PATH))
        await self.wait_for_requests(1)
        write = asyncio.create_task(client.post("/proxy/demo/item"))
        await self.wait_for_requests(2)
        self.release.set()
        await write
        await stale
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")

    async def test_admin_statistics_and_invalidation(self):
        client = await self.start()
        await client.get(PATH)
        stats = await client.get("/admin/cache", headers=self.admin)
        self.assertEqual(stats.json()["services"]["demo"]["misses"], 1)
        self.assertEqual(set(stats.json()["services"]), {"demo", "other"})
        response = await client.delete("/admin/cache/demo", headers=self.admin)
        self.assertEqual(response.status_code, 204)
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")
        for name in ("plain", "missing"):
            response = await client.delete(f"/admin/cache/{name}", headers=self.admin)
            self.assertEqual(response.status_code, 404)

    async def test_admin_routes_require_an_administrator_key(self):
        client = await self.start()
        await client.get(PATH)
        for method, url in (("GET", "/admin/cache"), ("DELETE", "/admin/cache/demo")):
            with self.subTest(method=method):
                client.headers.pop("X-API-Key", None)
                self.assertEqual((await client.request(method, url)).status_code, 401)
        star_key, star = make_key("star", ("*",))
        app = create_app({}, api_keys=[star])
        async with app.router.lifespan_context(app):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway.test") as other:
                response = await other.get("/admin/cache", headers={"X-API-Key": star_key})
        self.assertEqual(response.status_code, 403)  # "*" grants services, not administration.


@unittest.skipIf(RedisCache is None, "redis package is not installed")
class RedisOutageTests(CacheTestCase):
    """A broken cache is bypassed. The rate limiter keeps enforcing."""

    async def start_without_redis(self):
        unused = socket.socket()
        unused.bind(("127.0.0.1", 0))  # Bound but not listening: connections are refused.
        self.addCleanup(unused.close)
        cache = RedisCache(f"redis://127.0.0.1:{unused.getsockname()[1]}/0", timeout=0.2)
        self.addAsyncCleanup(cache.aclose)
        return await self.start(cache_store=cache, store=MemoryStore(FakeClock()), rate_limit=RateLimit(3, 1))

    async def test_requests_bypass_the_cache_and_stay_limited(self):
        client = await self.start_without_redis()
        with self.assertLogs("gateforge.redis_cache", "WARNING"):
            responses = [await client.get(PATH) for _ in range(4)]
        self.assertEqual([r.status_code for r in responses], [200, 200, 200, 429])
        self.assertEqual({r.headers[STATUS] for r in responses[:3]}, {"BYPASS"})
        self.assertEqual(self.stats()["errors"], 3)

    async def test_writes_succeed_and_invalidation_is_retried(self):
        client = await self.start_without_redis()
        with self.assertLogs("gateforge.redis_cache", "WARNING"):
            self.assertEqual((await client.post("/proxy/demo/item")).status_code, 200)
            self.assertEqual(self.app.state.cache._dirty, {"demo"})
            response = await client.delete("/admin/cache/demo", headers=self.admin)
        self.assertEqual(response.status_code, 503)


class RecoveredInvalidationTests(CacheTestCase):
    async def test_failed_invalidation_is_applied_before_the_next_read(self):
        from gateforge.cache import CacheUnavailable
        from gateforge.memory_cache import MemoryCache

        class Flaky(MemoryCache):
            down = False

            async def invalidate(self, service):
                if self.down:
                    raise CacheUnavailable
                await super().invalidate(service)

        store = Flaky(clock=self.clock)
        client = await self.start(cache_store=store)
        await client.get(PATH)
        store.down = True
        await client.post("/proxy/demo/item")
        refused = await client.get(PATH, headers={"Cache-Control": "no-cache"})
        self.assertEqual(refused.headers[STATUS], "BYPASS")  # Not the old entry.
        # What is forwarded depends on eligibility, not on whether the store answers.
        self.assertNotIn("cache-control", self.requests[-1].headers)
        store.down = False
        self.assertEqual((await client.get(PATH)).headers[STATUS], "MISS")

    async def test_background_repairs_a_failed_invalidation_without_another_request(self):
        from gateforge.cache import CacheUnavailable
        from gateforge.memory_cache import MemoryCache

        class Flaky(MemoryCache):
            down = False
            repaired = asyncio.Event()

            async def invalidate(self, service):
                if self.down:
                    raise CacheUnavailable
                await super().invalidate(service)
                self.repaired.set()

        store = Flaky(clock=self.clock)
        client = await self.start(cache_store=store)
        await client.get(PATH)
        store.down = True
        self.assertEqual((await client.post("/proxy/demo/item")).status_code, 200)
        self.assertEqual(self.app.state.cache._dirty, {"demo"})
        store.down = False
        await asyncio.wait_for(store.repaired.wait(), 3)
        self.assertEqual(self.app.state.cache._dirty, set())
        self.assertEqual(len(store), 0)


class PolicyChangeTests(CacheTestCase):
    """Two replicas share one store while their cache policy for a service differs."""

    def make_store(self):
        return MemoryCache(clock=self.clock)

    async def replicas(self, old, new):
        store = self.make_store()
        return (await self.start(old, cache_store=store)), (await self.start(new, cache_store=store))

    async def test_equivalent_policies_share_entries(self):
        old, new = await self.replicas({"ttl": 60, "credential_headers": ["X-A", "x-b"]},
                                       {"ttl": 60.0, "credential_headers": ["x-b", "x-a"], "scope": "client"})
        self.assertEqual((await old.get(PATH)).headers[STATUS], "MISS")
        self.assertEqual((await new.get(PATH)).headers[STATUS], "HIT")

    async def test_a_changed_policy_never_reads_the_other_entries(self):
        for change in ({"ttl": 5}, {"scope": "shared"}, {"max_entry_bytes": 1000},
                       {"credential_headers": ["x-tenant"]}):
            with self.subTest(change=change):
                old, new = await self.replicas({}, change)
                first = await old.get(PATH)
                changed = await new.get(PATH)
                self.assertEqual(changed.headers[STATUS], "MISS")
                self.assertEqual((await old.get(PATH)).text, first.text)
                self.assertEqual((await new.get(PATH)).text, changed.text)

    async def test_a_write_through_either_replica_invalidates_both(self):
        old, new = await self.replicas({}, {"ttl": 5})
        for writer in (old, new):
            await old.get(PATH)
            await new.get(PATH)
            await writer.post("/proxy/demo/item")
            self.assertEqual((await old.get(PATH)).headers[STATUS], "MISS")
            self.assertEqual((await new.get(PATH)).headers[STATUS], "MISS")


@needs_server
class RedisPolicyChangeTests(PolicyChangeTests, RedisFixture):
    async def asyncSetUp(self):
        await RedisFixture.asyncSetUp(self)
        await PolicyChangeTests.asyncSetUp(self)

    def make_store(self):
        # A fresh namespace per pair, so subtests do not see each other's entries.
        store = RedisCache(REDIS_URL, prefix=f"{self.prefix}{uuid.uuid4().hex}:", timeout=2)
        self.addAsyncCleanup(store.aclose)
        return store


class CacheSettingsTests(unittest.TestCase):
    def test_service_and_store_settings_are_validated(self):
        from gateforge.config import load_cache_settings, load_routes

        base = {"instances": ["http://a.test"]}
        for cache in (False, {}, {"ttl": 0}, {"ttl": True}, {"ttl": "60"}, {"ttl": 999999},
                      {"ttl": 1, "scope": "public"}, {"ttl": 1, "max_entry_bytes": 0},
                      {"ttl": 1, "max_entry_bytes": 10**9}, {"ttl": 1, "methods": ["POST"]},
                      *({"ttl": 1, "credential_headers": bad}
                        for bad in ("text", [42], ["x header"], ["x-é"], ["X-API-KEY"]))):
            with self.subTest(cache=cache), self.assertRaises(ValueError):
                load_routes({"demo": {**base, "cache": cache}})
        self.assertIsNone(load_routes({"demo": base})["demo"].cache)
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_cache_settings().backend, "memory")
        for env in ({"GATEFORGE_CACHE_BACKEND": "disk"}, {"GATEFORGE_CACHE_BACKEND": "redis"},
                    {"GATEFORGE_CACHE_MAX_BYTES": "0"}, {"GATEFORGE_CACHE_MAX_BYTES": "1e9"}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(ValueError):
                    load_cache_settings()
        with patch.dict(os.environ, {"GATEFORGE_CACHE_BACKEND": "redis",
                                     "GATEFORGE_CACHE_REDIS_URL": "redis://:secret@c.test/0"}, clear=True):
            self.assertNotIn("secret", repr(load_cache_settings()))
