"""Authentication, authorization and rate limiting through the HTTP interface."""

import asyncio
import logging
import os
import unittest
from unittest.mock import patch

import httpx
from support import UNLIMITED, FakeClock, make_key

from gateforge.main import create_app
from gateforge.memory_store import MemoryStore
from gateforge.ratelimit import RateLimit, StoreUnavailable

ROUTES = {"demo": "http://demo.test", "catalog": "http://catalog.test"}


class AccessTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.requests = []
        self.upstream_headers = {}
        self.clock = FakeClock()

    async def upstream(self, request):
        self.requests.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"), headers=self.upstream_headers)

    async def start(self, records, **options):
        options.setdefault("rate_limit", UNLIMITED)
        options.setdefault("store", MemoryStore(self.clock))
        self.app = create_app(ROUTES, httpx.MockTransport(self.upstream), api_keys=records, **options)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test",
        ))


class AuthenticationTests(AccessTestCase):
    async def test_every_credential_failure_looks_the_same_and_stops_at_the_gateway(self):
        api_key, record = make_key()
        revoked_key, revoked = make_key(revoked=True)
        expired_key, expired = make_key(expires_at="2000-01-01T00:00:00Z")
        unknown_key, _ = make_key()
        client = await self.start([record, revoked, expired])

        attempts = {
            "missing": [], "empty": [("X-API-Key", "")], "malformed": [("X-API-Key", "nonsense")],
            "unknown": [("X-API-Key", unknown_key)], "revoked": [("X-API-Key", revoked_key)],
            "expired": [("X-API-Key", expired_key)],
            "duplicated": [("X-API-Key", api_key), ("X-API-Key", api_key)],
            "bearer": [("Authorization", f"Bearer {api_key}")],
        }
        for name, headers in attempts.items():
            for method in ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
                with self.subTest(name=name, method=method):
                    response = await client.request(method, "/proxy/demo/x", headers=headers)
                    self.assertEqual(response.status_code, 401)
                    self.assertEqual(response.headers["www-authenticate"], "ApiKey")
                    self.assertNotIn("x-ratelimit-limit", response.headers)
                    if method != "HEAD":
                        self.assertEqual(response.json(), {"detail": "Invalid or missing API key"})
        # A key in the query string is not a credential.
        self.assertEqual((await client.get(f"/proxy/demo/x?api_key={api_key}")).status_code, 401)
        self.assertEqual(self.requests, [])

    async def test_key_expires_while_the_gateway_runs(self):
        api_key, record = make_key(expires_at="2030-01-01T00:00:00Z")
        wall = FakeClock(0)
        client = await self.start([record], clock=wall)
        headers = {"X-API-Key": api_key}
        self.assertEqual((await client.get("/proxy/demo/x", headers=headers)).status_code, 200)
        wall.now = 2_000_000_000
        self.assertEqual((await client.get("/proxy/demo/x", headers=headers)).status_code, 401)

    async def test_no_configured_keys_rejects_everything_except_health(self):
        with self.assertLogs("gateforge.main", "WARNING") as logs:
            client = await self.start([])
        self.assertIn("No API keys configured", logs.output[0])
        api_key, _ = make_key()
        response = await client.get("/proxy/demo/x", headers={"X-API-Key": api_key})
        self.assertEqual(response.status_code, 401)
        self.assertEqual((await client.get("/health")).status_code, 200)
        self.assertEqual((await client.get("/openapi.json")).status_code, 200)

    async def test_protected_by_default_when_the_environment_is_empty(self):
        with patch.dict(os.environ, {}, clear=True):
            app = create_app(transport=httpx.MockTransport(self.upstream))
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://gateway.test") as client:
                    self.assertEqual((await client.get("/proxy/demo/echo")).status_code, 401)
        self.assertEqual(self.requests, [])

    async def test_rejected_request_body_is_never_read(self):
        client = await self.start([])

        async def chunks():
            self.fail("An unauthenticated body must not be read")
            yield b""

        response = await client.post("/proxy/demo/x", content=chunks())
        self.assertEqual(response.status_code, 401)

    async def test_openapi_declares_the_key_on_proxy_routes_only(self):
        client = await self.start([])
        schema = (await client.get("/openapi.json")).json()
        self.assertEqual(schema["components"]["securitySchemes"]["APIKeyHeader"]["name"], "X-API-Key")
        for operation in schema["paths"]["/proxy/{service}/{path}"].values():
            self.assertEqual(operation["security"], [{"APIKeyHeader": []}])
            self.assertLessEqual({"401", "403", "429", "503"}, set(operation["responses"]))
        self.assertNotIn("security", schema["paths"]["/health"]["get"])


class AuthorizationTests(AccessTestCase):
    async def test_service_permissions(self):
        demo_key, demo = make_key("one", ("demo",))
        all_key, everything = make_key("two", ("*",))
        none_key, nothing = make_key("three", ())
        client = await self.start([demo, everything, nothing])

        for api_key, path, status in (
            (demo_key, "/proxy/demo/x", 200), (demo_key, "/proxy/catalog/x", 403),
            # A restricted key cannot tell unknown services from forbidden ones.
            (demo_key, "/proxy/missing/x", 403), (demo_key, "/proxy/DEMO/x", 403),
            (all_key, "/proxy/demo/x", 200), (all_key, "/proxy/catalog/x", 200),
            (all_key, "/proxy/missing/x", 404), (none_key, "/proxy/demo/x", 403),
        ):
            with self.subTest(path=path, status=status):
                response = await client.get(path, headers={"X-API-Key": api_key})
                self.assertEqual(response.status_code, status)
        self.assertEqual([request.url.host for request in self.requests],
                         ["demo.test", "demo.test", "catalog.test"])


class LeakageTests(AccessTestCase):
    async def test_key_is_not_forwarded_logged_or_echoed(self):
        api_key, record = make_key(services=("demo",))
        client = await self.start([record], rate_limit=RateLimit(1, 0.1))
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(f"{record.getMessage()} {record.__dict__}")

        root, handler = logging.getLogger(), Capture()
        previous = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            responses = [
                await client.get("/proxy/demo/x", headers={
                    "x-API-key": api_key, "Authorization": "Bearer upstream-token",
                }),
                await client.get("/proxy/demo/x", headers={"X-API-Key": api_key}),  # 429
                await client.get("/proxy/catalog/x", headers={"X-API-Key": api_key}),  # 403
                await client.get("/proxy/demo/x", headers={"X-API-Key": api_key + "x"}),  # 401
            ]
        finally:
            root.removeHandler(handler)
            root.setLevel(previous)

        self.assertEqual([r.status_code for r in responses], [200, 429, 403, 401])
        request, = self.requests
        self.assertNotIn("x-api-key", request.headers)
        # Upstream credentials in Authorization still pass through, as in Phase 1.
        self.assertEqual(request.headers["authorization"], "Bearer upstream-token")
        secret = api_key.split("_", 2)[2]
        self.assertNotIn(secret, str(request.headers.raw))
        self.assertTrue(records)
        self.assertNotIn(secret, "\n".join(records))
        for response in responses:
            self.assertNotIn(secret, response.text + str(response.headers))


class RateLimitHTTPTests(AccessTestCase):
    async def test_429_headers_and_recovery(self):
        api_key, record = make_key()
        client = await self.start([record], rate_limit=RateLimit(2, 0.5))
        headers = {"X-API-Key": api_key}

        first = await client.get("/proxy/demo/x", headers=headers)
        self.assertEqual(
            [first.headers[f"x-ratelimit-{name}"] for name in ("limit", "remaining", "reset")],
            ["2", "1", "2"])
        self.assertNotIn("retry-after", first.headers)
        await client.get("/proxy/demo/x", headers=headers)
        rejected = await client.get("/proxy/demo/x", headers=headers)
        self.assertEqual(rejected.status_code, 429)
        self.assertEqual(rejected.json(), {"detail": "Rate limit exceeded"})
        self.assertEqual(rejected.headers["retry-after"], "2")
        self.assertEqual(rejected.headers["x-ratelimit-remaining"], "0")
        self.assertEqual(len(self.requests), 2)

        self.clock.advance(2)
        self.assertEqual((await client.get("/proxy/demo/x", headers=headers)).status_code, 200)
        self.assertEqual((await client.get("/health")).status_code, 200)

    async def test_limits_are_per_client_not_per_key(self):
        first_key, first = make_key("shared")
        second_key, second = make_key("shared")
        other_key, other = make_key("other")
        client = await self.start([first, second, other], rate_limit=RateLimit(1, 1))
        statuses = [
            (await client.get("/proxy/demo/x", headers={"X-API-Key": key})).status_code
            for key in (first_key, second_key, other_key)
        ]
        self.assertEqual(statuses, [200, 429, 200])

    async def test_per_service_limit(self):
        api_key, record = make_key()
        client = await self.start([record], rate_limit=RateLimit(10, 1),
                                  service_rate_limits={"demo": {"capacity": 1, "refill_rate": 1}})
        statuses = [
            (await client.get(f"/proxy/{service}/x", headers={"X-API-Key": api_key})).status_code
            for service in ("demo", "demo", "catalog", "catalog")
        ]
        self.assertEqual(statuses, [200, 429, 200, 200])

    async def test_concurrent_requests_admit_exactly_the_capacity(self):
        api_key, record = make_key()
        client = await self.start([record], rate_limit=RateLimit(5, 1))
        responses = await asyncio.gather(*(
            client.get("/proxy/demo/x", headers={"X-API-Key": api_key}) for _ in range(16)
        ))
        self.assertEqual(sorted(r.status_code for r in responses), [200] * 5 + [429] * 11)
        self.assertEqual(len(self.requests), 5)

    async def test_busy_reply_costs_no_token_and_anonymous_callers_still_get_401(self):
        api_key, record = make_key()
        headers = {"X-API-Key": api_key}
        client = await self.start([record], rate_limit=RateLimit(1, 1))
        slots = self.app.state.proxy_slots
        self.app.state.proxy_slots = asyncio.Semaphore(0)
        self.assertEqual((await client.get("/proxy/demo/x", headers=headers)).status_code, 503)
        self.assertEqual((await client.get("/proxy/demo/x")).status_code, 401)
        self.app.state.proxy_slots = slots
        self.assertEqual((await client.get("/proxy/demo/x", headers=headers)).status_code, 200)

    async def test_gateway_errors_after_admission_are_charged_and_labelled(self):
        api_key, record = make_key()
        headers = {"X-API-Key": api_key}
        client = await self.start([record], rate_limit=RateLimit(3, 1))
        invalid = await client.get("/proxy/demo/x%5Cy", headers=headers)
        self.assertEqual((invalid.status_code, invalid.headers["x-ratelimit-remaining"]), (400, "2"))

    async def test_upstream_rate_limit_fields_are_replaced(self):
        api_key, record = make_key()
        client = await self.start([record], rate_limit=RateLimit(3, 1))
        self.upstream_headers = {"X-RateLimit-Remaining": "999", "X-Demo": "keep"}
        response = await client.get("/proxy/demo/x", headers={"X-API-Key": api_key})
        self.assertEqual(response.headers.get_list("x-ratelimit-remaining"), ["2"])
        self.assertEqual(response.headers["x-demo"], "keep")

    async def test_unavailable_store_fails_closed(self):
        class BrokenStore(MemoryStore):
            async def consume(self, buckets):
                raise StoreUnavailable

        api_key, record = make_key()
        client = await self.start([record], store=BrokenStore())
        response = await client.get("/proxy/demo/x", headers={"X-API-Key": api_key})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"detail": "Rate limiter unavailable"})
        self.assertEqual(response.headers["retry-after"], "1")
        self.assertEqual(self.requests, [])
        self.assertEqual((await client.get("/health")).status_code, 200)
