import asyncio
import importlib.util
import json
import os
import socket
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
from support import UNLIMITED, FakeClock, make_key

from gateforge.health import probe_delay
from gateforge.main import create_app
from gateforge.memory_store import MemoryStore
from gateforge.ratelimit import RateLimit
from gateforge.state import GatewayState

PROXY = "/proxy/demo/item"
ANALYTICS = "/admin/analytics"


class ObservabilityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.caller, regular = make_key("caller", ("demo",))
        self.admin, admin = make_key("ops", (), admin=True)
        self.scraper, scraper = make_key("scraper", (), metrics=True)
        self.records = [regular, admin, scraper]
        self.calls = []

    @staticmethod
    def headers(key):
        return {"X-API-Key": key}

    async def upstream(self, request):
        self.calls.append(request)
        return httpx.Response(200, stream=httpx.ByteStream(b"ok"))

    async def start(self, routes=None, *, handler=None, start=True, **options):
        options.setdefault("api_keys", self.records)
        options.setdefault("rate_limit", UNLIMITED)
        app = create_app(routes if routes is not None else {"demo": "http://private-origin.test"},
                         httpx.MockTransport(handler or self.upstream), **options)
        if start:
            await self.enterAsyncContext(app.router.lifespan_context(app))
        client = await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://gateway.test",
        ))
        return app, client

    async def scrape(self, client):
        response = await client.get("/metrics", headers=self.headers(self.scraper))
        self.assertEqual(response.status_code, 200)
        self.assertIn("version=0.0.4", response.headers["content-type"])
        return response.text

    async def test_started_application_provides_everything_handlers_read(self):
        app, _ = await self.start()
        for name in GatewayState.__annotations__:
            self.assertTrue(hasattr(app.state, name), name)

    async def test_counters_histograms_cache_and_access_events(self):
        _, client = await self.start({"demo": {"instances": ["http://private-origin.test"],
                                              "health_check": None, "cache": {"ttl": 60}}},
                                     rate_limit=RateLimit(3, 1), store=MemoryStore(FakeClock()))
        headers = self.headers(self.caller)
        self.assertEqual((await client.get(PROXY)).status_code, 401)
        self.assertEqual((await client.get("/proxy/forbidden-secret/item", headers=headers)).status_code, 403)
        self.assertEqual((await client.get(PROXY, headers=headers)).headers["x-gateforge-cache"], "MISS")
        self.assertEqual((await client.get(PROXY, headers=headers)).headers["x-gateforge-cache"], "HIT")
        self.assertEqual((await client.get(PROXY, headers={**headers, "X-Auth-Token": "private"})).status_code, 200)
        self.assertEqual((await client.get(PROXY, headers=headers)).status_code, 429)
        metrics = await self.scrape(client)
        for expected in (
            "gateforge_http_requests_started_total 7", "gateforge_http_active_requests 1",
            'gateforge_http_requests_total{service="demo",method="GET",status_class="2xx"} 3',
            'gateforge_http_requests_total{service="demo",method="GET",status_class="4xx"} 1',
            'gateforge_http_request_duration_seconds_bucket{service="demo",le="+Inf"} 4',
            'gateforge_http_request_duration_seconds_count{service="demo"} 4',
            'gateforge_auth_failures_total{surface="proxy",reason="invalid_key"} 1',
            'gateforge_auth_failures_total{surface="proxy",reason="forbidden"} 1',
            'gateforge_rate_limit_requests_total{service="demo",result="rejected"} 1',
            'gateforge_cache_requests_total{service="demo",result="hit"} 1',
            'gateforge_cache_requests_total{service="demo",result="miss"} 1',
            'gateforge_cache_requests_total{service="demo",result="bypass"} 1',
            'gateforge_upstream_requests_total{service="demo",upstream="backend-1",result="success"} 2',
        ):
            self.assertIn(expected, metrics)
        self.assertNotIn("forbidden-secret", metrics)
        self.assertNotIn("private-origin.test", metrics)
        elapsed = next(line.rsplit(" ", 1)[1] for line in metrics.splitlines()
                       if line.startswith('gateforge_http_request_duration_seconds_sum{service="demo"}'))
        self.assertGreater(float(elapsed), 0)

    async def test_scrapes_observe_inflight_requests_and_workers_do_not_share_counts(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def handler(request):
            entered.set()
            await release.wait()
            return await self.upstream(request)

        _, first = await self.start(handler=handler)
        _, second = await self.start()
        pending = asyncio.create_task(first.get(PROXY, headers=self.headers(self.caller)))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            self.assertIn("gateforge_http_active_requests 2", await self.scrape(first))
            separate = await self.scrape(second)
            self.assertIn("gateforge_http_active_requests 1", separate)
            self.assertIn("gateforge_http_requests_started_total 1", separate)
            self.assertNotIn('gateforge_http_request_duration_seconds_count{service="demo"}', separate)
        finally:
            release.set()
            await pending
        self.assertIn('gateforge_http_request_duration_seconds_count{service="demo"} 1', await self.scrape(first))

    async def test_bounded_labels_for_arbitrary_paths_methods_and_headers(self):
        app, client = await self.start()
        for index in range(25):
            sentinel = f"user-generated-{index}"
            await client.request(f"CUSTOM{index}", f"/not-a-route/{sentinel}?secret={sentinel}")
            await client.get(f"/proxy/{sentinel}/x", headers=self.headers(self.caller))
        self.assertEqual(set(app.state.metrics.durations), {""})
        self.assertEqual(len(app.state.metrics.responses), 2)
        text = await self.scrape(client)
        self.assertNotIn("CUSTOM", text)
        self.assertNotIn("user-generated", text)
        self.assertIn('method="OTHER"', text)

    async def test_correlated_json_and_sensitive_request_material_is_absent(self):
        with patch.dict(os.environ, {"GATEFORGE_LOG_LEVEL": "INFO"}):
            _, client = await self.start()
        token = self.caller
        verified = str(uuid4())
        headers = {**self.headers(token), "Authorization": "Bearer upstream-secret", "Cookie": "session=cookie-secret",
                   "X-Request-ID": verified}
        with self.assertLogs("gateforge.events", "INFO") as logged:
            result = await client.post(f"{PROXY}/path-secret?token=query-secret", headers=headers, content="body-secret")
            replaced = await client.get(PROXY, headers={**self.headers(token), "X-Request-ID": token})
            duplicated = await client.get(PROXY, headers=[("X-API-Key", token), ("X-Request-ID", verified),
                                                          ("X-Request-ID", str(uuid4()))])
        self.assertEqual(result.headers["x-request-id"], verified)
        for response in (replaced, duplicated):
            generated = response.headers["x-request-id"]
            self.assertEqual(str(UUID(generated)), generated)
            self.assertNotIn(generated, (verified, token))
        self.assertTrue(all("x-request-id" not in request.headers for request in self.calls))
        record = json.loads(logged.records[0].getMessage())
        self.assertEqual((record["event"], record["request_id"], record["method"], record["status"]),
                         ("request_completed", verified, "POST", 200))
        self.assertEqual((record["service"], record["upstream"], record["retries"]), ("demo", "backend-1", 0))
        self.assertTrue(record["timestamp"].endswith("Z"))
        self.assertIsNotNone(datetime.fromisoformat(record["timestamp"]).tzinfo)
        log_text = "\n".join(record.getMessage() for record in logged.records)
        for secret in (token, "upstream-secret", "cookie-secret", "path-secret", "query-secret", "body-secret",
                       "private-origin.test"):
            self.assertNotIn(secret, log_text)

    async def test_error_log_category_and_observability_failure_isolation(self):
        with patch.dict(os.environ, {"GATEFORGE_LOG_LEVEL": "INFO"}):
            app, client = await self.start()
        with self.assertLogs("gateforge.events", "INFO") as captured:
            await client.get(PROXY)
        self.assertEqual(json.loads(captured.records[0].getMessage())["error_category"], "authentication")
        with patch.object(app.state.metrics, "event", side_effect=RuntimeError), \
             patch.object(app.state.metrics, "start_request", side_effect=RuntimeError), \
             patch("gateforge.observability.logger.log", side_effect=RuntimeError):
            self.assertEqual((await client.get(PROXY, headers=self.headers(self.caller))).status_code, 200)
        self.assertEqual(app.state.metrics.active, 0)
        with patch.object(app.state.metrics, "render", side_effect=RuntimeError("private-origin.test")):
            response = await client.get("/metrics", headers=self.headers(self.scraper))
            self.assertEqual((response.status_code, response.json()), (503, {"detail": "Metrics unavailable"}))

    async def test_permissions_schema_and_liveness_versus_readiness(self):
        app, client = await self.start({"demo": "http://private-origin.test", "unused": "http://other-origin.test"})
        for path in ("/metrics", ANALYTICS + "/overview", ANALYTICS + "/services",
                     ANALYTICS + "/services/demo", ANALYTICS + "/health"):
            self.assertEqual((await client.get(path)).status_code, 401)
            self.assertEqual((await client.get(path, headers=self.headers(self.caller))).status_code, 403)
            self.assertEqual((await client.get(path, headers=self.headers(self.admin))).status_code, 200)
        self.assertEqual((await client.get(ANALYTICS + "/overview", headers=self.headers(self.scraper))).status_code, 403)
        self.assertEqual((await client.get(PROXY, headers=self.headers(self.scraper))).status_code, 403)
        self.assertEqual((await client.delete(ANALYTICS + "/services/demo", headers=self.headers(self.admin))).status_code, 405)
        snapshot = await client.get(ANALYTICS + "/services/demo", headers=self.headers(self.admin))
        self.assertEqual(snapshot.headers["cache-control"], "no-store")
        self.assertEqual(snapshot.json()["schema_version"], 1)
        self.assertEqual(snapshot.json()["scope"], "worker")
        self.assertEqual(snapshot.json()["upstreams"][0]["id"], "backend-1")
        self.assertNotIn("private-origin.test", snapshot.text)
        self.assertEqual((await client.get(ANALYTICS + "/services/missing", headers=self.headers(self.admin))).status_code, 404)
        app.state.backend_pools["demo"].backends[0].healthy = False
        health = await client.get(ANALYTICS + "/health", headers=self.headers(self.admin))
        self.assertEqual((health.status_code, health.json()["ready"], health.json()["reason"]),
                         (503, False, "no_routable_service"))
        self.assertEqual((await client.get("/health")).json(), {"status": "ok", "version": "0.2.0"})

    async def test_readiness_waits_for_probe_and_records_health_check_result(self):
        release, started = asyncio.Event(), asyncio.Event()

        async def handler(request):
            started.set()
            await release.wait()
            return await self.upstream(request)

        app, client = await self.start({"demo": {"instances": ["http://private-origin.test"],
                                                "health_check": {"jitter": 0}}}, handler=handler)
        await asyncio.wait_for(started.wait(), 2)
        admin = self.headers(self.admin)
        self.assertEqual((await client.get(ANALYTICS + "/health", headers=admin)).status_code, 503)
        release.set()
        async with asyncio.timeout(2):
            while not app.state.backend_pools["demo"].backends[0].probe_succeeded:
                await asyncio.sleep(0.01)
        self.assertEqual((await client.get(ANALYTICS + "/health", headers=admin)).status_code, 200)
        self.assertIn('gateforge_health_checks_total{service="demo",upstream="backend-1",result="success"} 1',
                      await self.scrape(client))

    async def test_custom_500_classification_emits_instance_log_and_transition_metric(self):
        async def handler(request):
            self.calls.append(request)
            return httpx.Response(500, stream=httpx.ByteStream(b"origin error"))

        routes = {"demo": {"instances": ["http://private-origin.test"], "health_check": None,
                           "circuit_breaker": {"failure_threshold": 2, "failure_statuses": [500]}}}
        with patch.dict(os.environ, {"GATEFORGE_LOG_LEVEL": "WARNING"}):
            app, client = await self.start(routes, handler=handler)
        with self.assertLogs("gateforge.events", "WARNING") as captured:
            ids = []
            for expected in (500, 500, 503):
                response = await client.get(PROXY, headers=self.headers(self.caller))
                self.assertEqual(response.status_code, expected)
                ids.append(response.headers["x-request-id"])
        transitions = [record for line in captured.records if (record := json.loads(line.getMessage()))["event"] == "circuit_transition"]
        self.assertEqual([(event["service"], event["upstream"], event["state"]) for event in transitions],
                         [("demo", "backend-1", "open")])
        self.assertEqual(transitions[0]["request_id"], ids[1])
        self.assertTrue(app.state.backend_pools["demo"].backends[0].healthy)
        self.assertEqual(len(self.calls), 2)
        metrics = await self.scrape(client)
        self.assertIn('gateforge_circuit_transitions_total{service="demo",upstream="backend-1",from_state="closed",to_state="open"} 1', metrics)
        self.assertIn('gateforge_circuit_state{service="demo",upstream="backend-1",state="open"} 1', metrics)
        self.assertIn('gateforge_upstream_requests_total{service="demo",upstream="backend-1",result="failure"} 2', metrics)

    async def test_failover_records_one_alternate_for_one_quota_decision(self):
        async def handler(request):
            if request.url.host == "first.test":
                raise httpx.ConnectError("internal address")
            return await self.upstream(request)

        _, client = await self.start({"demo": {"instances": ["http://first.test", "http://second.test"],
                                              "health_check": None}}, handler=handler)
        self.assertEqual((await client.get(PROXY, headers=self.headers(self.caller))).status_code, 200)
        metrics = await self.scrape(client)
        self.assertIn('gateforge_failover_total{service="demo",result="attempted"} 1', metrics)
        self.assertIn('gateforge_failover_total{service="demo",result="succeeded"} 1', metrics)
        self.assertIn('gateforge_rate_limit_requests_total{service="demo",result="allowed"} 1', metrics)

    @unittest.skipUnless(importlib.util.find_spec("redis"), "redis package is not installed")
    async def test_redis_consume_cache_and_readiness_failures_are_distinguished(self):
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            url = f"redis://127.0.0.1:{unused.getsockname()[1]}/0"
            routes = {"demo": {"instances": ["http://private-origin.test"], "health_check": None, "cache": {"ttl": 10}}}
            with patch.dict(os.environ, {"GATEFORGE_RATE_LIMIT_BACKEND": "redis", "GATEFORGE_REDIS_URL": url}):
                _, limiter = await self.start(routes)
            with patch.dict(os.environ, {"GATEFORGE_CACHE_BACKEND": "redis", "GATEFORGE_CACHE_REDIS_URL": url}):
                _, cache = await self.start(routes)
            self.assertEqual((await limiter.get(PROXY, headers=self.headers(self.caller))).status_code, 503)
            response = await limiter.get(ANALYTICS + "/health", headers=self.headers(self.admin))
            self.assertEqual((response.status_code, response.json()["reason"]), (503, "rate_limiter_unavailable"))
            self.assertEqual((await limiter.get("/health")).status_code, 200)
            limiter_text = await self.scrape(limiter)
            self.assertIn('gateforge_redis_operation_failures_total{store="rate_limit",operation="consume"} 1', limiter_text)
            self.assertIn('gateforge_redis_operation_failures_total{store="rate_limit",operation="ping"} 1', limiter_text)
            self.assertEqual((await cache.get(PROXY, headers=self.headers(self.caller))).headers["x-gateforge-cache"], "BYPASS")
            self.assertIn('gateforge_redis_operation_failures_total{store="cache",operation="lookup"} 1', await self.scrape(cache))


class ProbeSchedulingTests(unittest.TestCase):
    def test_jitter_has_expected_startup_and_recurring_bounds(self):
        with patch("gateforge.health.uniform", side_effect=lambda low, high: low):
            self.assertEqual(probe_delay(10, 0.2, initial=True), 0)
            self.assertEqual(probe_delay(10, 0.2), 8)
        with patch("gateforge.health.uniform", side_effect=lambda low, high: high):
            self.assertEqual(probe_delay(10, 0.2, initial=True), 2)
            self.assertEqual(probe_delay(10, 0.2), 12)
            self.assertEqual(probe_delay(10, 0), 10)
