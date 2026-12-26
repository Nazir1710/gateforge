import asyncio
import unittest
from unittest.mock import patch

import httpx
from support import UNLIMITED, FakeClock, make_key

from gateforge.main import create_app
from gateforge.memory_store import MemoryStore
from gateforge.ratelimit import RateLimit

PATH = "/proxy/demo/echo?item=1&item=2"


async def wait_until(predicate):
    async with asyncio.timeout(3):
        while not predicate():
            await asyncio.sleep(0.01)


class ResilienceTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, handler, *, health=None, **options):
        key, record = make_key(services=("demo",))
        self.app = create_app({"demo": {
            "instances": ["http://first.test/v1", "http://second.test/v2", "http://third.test/v3"],
            "health_check": health,
        }}, httpx.MockTransport(handler), api_keys=[record], **options)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.backends = self.app.state.backend_pools["demo"].backends
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test",
            headers={"X-API-Key": key},
        ))

    async def test_safe_failover_charges_each_bucket_once_after_authorization(self):
        requests = []

        async def reply(request):
            requests.append(request)
            if request.url.host == "first.test":
                raise httpx.ConnectError("refused")
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

        client = await self.start(reply, store=MemoryStore(FakeClock()), rate_limit=RateLimit(2, 1),
                                  service_rate_limits={"demo": {"capacity": 1, "refill_rate": 1}})
        caller_key = client.headers.pop("X-API-Key")
        self.assertEqual((await client.get(PATH)).status_code, 401)
        client.headers["X-API-Key"] = caller_key
        self.assertEqual((await client.get("/proxy/other/echo")).status_code, 403)
        self.assertEqual(requests, [])
        response = await client.get(PATH)
        self.assertEqual((response.status_code, response.headers["x-ratelimit-remaining"]), (200, "0"))
        self.assertEqual([r.url.raw_path for r in requests], [b"/v1/echo?item=1&item=2", b"/v2/echo?item=1&item=2"])
        self.assertTrue(all("x-api-key" not in request.headers for request in requests))
        self.assertEqual((await client.get(PATH)).status_code, 429)
        result = await self.app.state.limiter.check("tester", "unlimited-service")
        self.assertTrue(result.allowed)  # Exactly one of the two client tokens was spent in failover.
        self.assertEqual(len(requests), 2)

    async def test_failover_attempts_only_one_alternate(self):
        attempts = []

        async def reply(request):
            attempts.append(request.url.host)
            raise httpx.ConnectTimeout("connect deadline")

        client = await self.start(reply)
        response = await client.get(PATH)
        self.assertEqual(response.status_code, 504)
        self.assertEqual(attempts, ["first.test", "second.test"])
        self.assertEqual([item.active_requests for item in self.backends], [0, 0, 0])

    async def test_head_and_options_can_fail_over_after_a_connect_timeout(self):
        attempts = []

        async def reply(request):
            attempts.append((request.method, request.url.host))
            if len(attempts) % 2 == 1:
                raise httpx.ConnectTimeout("connect deadline")
            return httpx.Response(204, stream=httpx.ByteStream(b""))

        client = await self.start(reply)
        self.assertEqual((await client.head(PATH)).status_code, 204)
        self.assertEqual((await client.options(PATH)).status_code, 204)
        self.assertEqual(attempts, [("HEAD", "first.test"), ("HEAD", "second.test"),
                                    ("OPTIONS", "third.test"), ("OPTIONS", "first.test")])

    async def test_unsafe_methods_and_nonempty_safe_requests_never_replay(self):
        attempts = []

        async def reply(request):
            attempts.append(request.method)
            raise httpx.ConnectError("refused")

        client = await self.start(reply)
        for method in ("POST", "PUT", "PATCH", "DELETE", "GET"):
            with self.subTest(method=method):
                response = await client.request(method, PATH, content=b"data")
                self.assertEqual(response.status_code, 502)
        self.assertEqual(attempts, ["POST", "PUT", "PATCH", "DELETE", "GET"])

    async def test_ambiguous_failures_and_upstream_statuses_are_not_replayed(self):
        attempts = []

        class LateError(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b"partial"
                raise httpx.ConnectError("already received headers")

        async def reply(request):
            attempts.append(request.url.path)
            match request.url.path.split("/")[-1]:
                case "read":
                    raise httpx.ReadTimeout("no reply")
                case "write":
                    raise httpx.WriteError("interrupted")
                case "late":
                    return httpx.Response(200, stream=LateError())
                case _:
                    return httpx.Response(503, stream=httpx.ByteStream(b"upstream busy"))

        client = await self.start(reply)
        for suffix, status in (("read", 504), ("write", 502), ("late", 502), ("status", 503)):
            response = await client.get(f"/proxy/demo/{suffix}")
            self.assertEqual(response.status_code, status)
        self.assertEqual([path.split("/")[-1] for path in attempts], ["read", "write", "late", "status"])

    async def test_one_deadline_cancels_the_alternate_and_releases_both_leases(self):
        attempts = []

        async def reply(request):
            attempts.append(request.url.host)
            if len(attempts) == 1:
                raise httpx.ConnectError("refused")
            await asyncio.Event().wait()

        client = await self.start(reply)
        with patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.1):
            response = await client.get(PATH)
        self.assertEqual(response.status_code, 504)
        self.assertEqual(attempts, ["first.test", "second.test"])
        self.assertEqual([item.active_requests for item in self.backends], [0, 0, 0])

    async def test_passive_failures_exclude_and_active_probes_restore_instances(self):
        ready = {"first.test": False, "second.test": True, "third.test": True}
        data_attempts = []
        probe_paths = set()

        async def reply(request):
            self.assertNotIn("x-api-key", request.headers)
            if request.url.path.endswith("/ready"):
                probe_paths.add(request.url.path)
                status = 200 if ready[request.url.host] else 503
            else:
                data_attempts.append(request.url.host)
                status = 200 if ready[request.url.host] else 503
            return httpx.Response(status, stream=httpx.ByteStream(b""))

        client = await self.start(reply, health={"path": "/ready", "interval": 0.1,
                                                 "failure_threshold": 2, "recovery_threshold": 2},
                                  rate_limit=UNLIMITED)
        first, second, third = self.backends
        await client.get(PATH)
        await wait_until(lambda: not first.healthy)
        data_attempts.clear()
        self.assertEqual([(await client.get(PATH)).status_code for _ in range(4)], [200] * 4)
        self.assertCountEqual(data_attempts, ["second.test"] * 2 + ["third.test"] * 2)
        await wait_until(lambda: len(probe_paths) == 3)
        self.assertEqual(probe_paths, {"/v1/ready", "/v2/ready", "/v3/ready"})

        for name in ready:
            ready[name] = False
        await wait_until(lambda: not second.healthy and not third.healthy)
        before = len(data_attempts)

        async def body():
            self.fail("An unavailable backend must not require the caller's body")
            yield b""

        response = await client.post(PATH, content=body())
        self.assertEqual((response.status_code, response.json()), (503, {"detail": "No healthy upstream instances"}))
        self.assertIn("x-ratelimit-remaining", response.headers)
        self.assertEqual(len(data_attempts), before)
        self.assertEqual((await client.get("/health")).json(), {"status": "ok", "version": "0.1.0"})

        ready["first.test"] = True
        await wait_until(lambda: first.healthy)
        self.assertEqual((await client.get(PATH)).status_code, 200)
        self.assertEqual(data_attempts[-1], "first.test")

    async def test_passive_failure_removes_backend_while_active_probe_is_pending(self):
        probe_running = asyncio.Event()

        async def reply(request):
            if request.url.path.endswith("/health"):
                probe_running.set()
                await asyncio.Event().wait()
            status = 503 if request.url.host == "first.test" else 200
            return httpx.Response(status, stream=httpx.ByteStream(b""))

        client = await self.start(reply, health={"failure_threshold": 1, "timeout": 2})
        await asyncio.wait_for(probe_running.wait(), timeout=1)
        response = await client.get(PATH)
        self.assertEqual(response.status_code, 503)  # Upstream status, so no replay.
        self.assertFalse(self.backends[0].healthy)
        self.assertEqual([backend.request_attempts for backend in self.backends], [1, 0, 0])
        for _ in range(4):
            self.assertEqual((await client.get(PATH)).status_code, 200)
        self.assertEqual([backend.request_attempts for backend in self.backends], [1, 2, 2])

    async def test_probe_timeout_and_shutdown_cancel_inflight_probe_before_closing_client(self):
        inflight = set()
        started = asyncio.Event()
        attempts = 0

        async def stalled_probe(request):
            nonlocal attempts
            task = asyncio.current_task()
            inflight.add(task)
            attempts += 1
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                inflight.remove(task)

        class ProbeTransport(httpx.MockTransport):
            async def aclose(inner_self):
                self.assertFalse(inflight)

        app = create_app({"demo": {
            "instances": ["http://first.test"],
            "health_check": {"interval": 0.1, "timeout": 0.1, "failure_threshold": 1},
        }}, health_transport=ProbeTransport(stalled_probe), api_keys=[])
        async with app.router.lifespan_context(app):
            await asyncio.wait_for(started.wait(), timeout=2)
            backend, = app.state.backend_pools["demo"].backends
            await wait_until(lambda: not backend.healthy)
            await wait_until(lambda: attempts >= 2)
            self.assertTrue(inflight)
        self.assertFalse(inflight)
        self.assertTrue(app.state.client.is_closed)

    async def test_unexpected_probe_error_does_not_stop_monitoring_or_the_gateway(self):
        probes = []

        async def reply(request):
            if request.url.path.endswith("/health"):
                probes.append(request.url.host)
                if request.url.host == "first.test":
                    raise RuntimeError("probe bug with a private detail")
                return httpx.Response(200)
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

        with self.assertLogs("gateforge.health", "WARNING") as logs:
            client = await self.start(reply, health={"interval": 0.1, "failure_threshold": 1})
            await wait_until(lambda: not self.backends[0].healthy)
            await wait_until(lambda: probes.count("first.test") >= 3)
        self.assertNotIn("private detail", "\n".join(logs.output))
        self.assertFalse(self.app.state.client.is_closed)
        self.assertEqual((await client.get(PATH)).status_code, 200)
