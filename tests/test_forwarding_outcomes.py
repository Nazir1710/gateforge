"""What each kind of upstream attempt leads to: the reply, the log, the metrics and invalidation."""

import asyncio
import json
import unittest
from unittest.mock import patch

import httpx
from support import UNLIMITED, make_key

from gateforge.main import create_app

OK, STALL, BIG = "ok", "stall", "oversize"


class ForwardingOutcomeTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, *behaviors):
        """``behaviors`` are consumed one per upstream attempt."""
        self.behaviors = list(behaviors)
        self.entered = asyncio.Event()
        key, record = make_key(services=("demo",))
        self.app = create_app(
            {"demo": {"instances": ["http://a.test", "http://b.test"], "health_check": None, "cache": {"ttl": 60}}},
            httpx.MockTransport(self.upstream), api_keys=[record], rate_limit=UNLIMITED)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.backends = self.app.state.backend_pools["demo"].backends
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test", headers={"X-API-Key": key}))

    async def upstream(self, request):
        behavior = self.behaviors.pop(0)
        self.entered.set()
        if behavior == STALL:
            await asyncio.Event().wait()
        if behavior == OK:
            return httpx.Response(200, stream=httpx.ByteStream(b"ok"))
        if behavior == BIG:
            return httpx.Response(200, stream=httpx.ByteStream(b"x" * 9))
        if isinstance(behavior, int):
            return httpx.Response(behavior, stream=httpx.ByteStream(b""))
        raise behavior("injected")

    def events(self, name):
        return {labels[1:]: count for labels, count in self.app.state.metrics.events[name].items()}

    async def observe(self, client, method):
        with self.assertLogs("gateforge.events", "INFO") as logs:
            response = await client.request(method, "/proxy/demo/item")
        completed, = [event for line in logs.records
                      if (event := json.loads(line.getMessage()))["event"] == "request_completed"]
        return (response.status_code, completed["error_category"], self.events("upstream_requests_total"),
                self.events("failover_total"), [backend.active_requests for backend in self.backends])

    async def test_safe_requests(self):
        first, second = "backend-1", "backend-2"
        refused, slow = httpx.ConnectError, httpx.ConnectTimeout
        failed = {(first, "failure"): 1}
        local = {(first, "local_error"): 1}
        both = {(first, "failure"): 1, (second, "failure"): 1}
        lost = {("attempted",): 1, ("failed",): 1}
        cases = {  # attempts: status, log category, upstream_requests_total, failover_total
            "reply": ([OK], 200, None, {(first, "success"): 1}, {}),
            "gateway status": ([503], 503, "upstream_status", failed, {}),
            "application error": ([500], 500, "upstream_status", failed, {}),
            "failover": ([refused, OK], 200, None, {(first, "failure"): 1, (second, "success"): 1},
                         {("attempted",): 1, ("succeeded",): 1}),
            "alternate times out": ([refused, slow], 504, "upstream_timeout", both, lost),
            "alternate refuses": ([slow, refused], 502, "upstream_transport", both, lost),
            "read timeout": ([httpx.ReadTimeout], 504, "upstream_timeout", failed, {}),
            "write error": ([httpx.WriteError], 502, "upstream_transport", failed, {}),
            "pool busy": ([httpx.PoolTimeout], 503, "upstream_pool_busy", local, {}),
            "other transport error": ([httpx.ProxyError], 502, "upstream_transport", local, {}),
            "reply too large": ([BIG], 502, "server_error", local, {}),
            "deadline": ([STALL], 504, "upstream_timeout", failed, {}),
        }
        for name, (behaviors, status, category, attempts, failover) in cases.items():
            with self.subTest(name), patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.1), \
                    patch("gateforge.proxy.MAX_RESPONSE", 8):
                client = await self.start(*behaviors)
                self.assertEqual(await self.observe(client, "GET"), (status, category, attempts, failover, [0, 0]))

    async def test_the_only_instance_that_can_be_tried_reports_its_own_failure(self):
        for failure, status in ((httpx.ConnectTimeout, 504), (httpx.ConnectError, 502)):
            with self.subTest(failure=failure):
                client = await self.start(failure)
                self.backends[1].healthy = False
                self.assertEqual((await self.observe(client, "GET"))[0], status)

    async def test_which_write_failures_invalidate(self):
        cases = {  # attempt: status, whether the service's entries are invalidated
            OK: (200, True), BIG: (502, True), STALL: (504, True), 503: (503, True),
            httpx.ReadTimeout: (504, True), httpx.WriteError: (502, True), httpx.ProxyError: (502, True),
            httpx.ConnectError: (502, False), httpx.ConnectTimeout: (504, False), httpx.PoolTimeout: (503, False),
        }
        for behavior, (status, invalidates) in cases.items():
            with self.subTest(behavior=behavior), patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.1), \
                    patch("gateforge.proxy.MAX_RESPONSE", 8):
                client = await self.start(behavior)
                self.assertEqual((await client.put("/proxy/demo/item")).status_code, status)
                self.assertEqual(self.app.state.cache._revisions["demo"], int(invalidates))

    async def test_nothing_to_try_is_classified_and_leaves_entries_alone(self):
        for category in ("no_healthy_upstream", "circuit_open"):
            with self.subTest(category=category):
                client = await self.start()
                for backend in self.backends:
                    if category == "circuit_open":
                        for _ in range(backend.breaker.config.failure_threshold):
                            backend.breaker.record(backend.breaker.generation, False)
                    else:
                        backend.healthy = False
                self.assertEqual((await self.observe(client, "PUT"))[:4], (503, category, {}, {}))
                self.assertEqual(self.app.state.cache._revisions["demo"], 0)

    async def test_a_caller_who_leaves_is_not_a_failure_of_the_instance(self):
        client = await self.start(STALL)
        with self.assertLogs("gateforge.events", "INFO") as logs:
            task = asyncio.create_task(client.put("/proxy/demo/item"))
            await asyncio.wait_for(self.entered.wait(), 2)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.assertIn('"error_category":"cancelled"', logs.output[-1])
        self.assertEqual(self.events("upstream_requests_total"), {("backend-1", "cancelled"): 1})
        self.assertEqual((self.backends[0].healthy, self.backends[0].breaker.failures,
                          self.backends[0].active_requests), (True, 0, 0))
        # The write may have reached the upstream.
        self.assertEqual(self.app.state.cache._revisions["demo"], 1)
