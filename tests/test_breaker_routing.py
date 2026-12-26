"""Circuit breakers through the HTTP interface: routing, classification and recovery."""

import asyncio
import unittest
from unittest.mock import patch

import httpx
from support import UNLIMITED, FakeClock, make_key

from gateforge.circuit import CLOSED, HALF_OPEN, OPEN
from gateforge.main import create_app
from gateforge.memory_store import MemoryStore
from gateforge.ratelimit import RateLimit

PATH = "/proxy/demo/x"


def reply_with(status):
    return httpx.Response(status, stream=httpx.ByteStream(b""))


class BreakerTestCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock()
        self.attempts = []
        # host -> status code, exception class or coroutine function; default 200
        self.behaviour = {}
        self.ready = True

    async def upstream(self, request):
        if request.url.path.endswith("/health"):
            return reply_with(200 if self.ready else 503)
        host = request.url.host
        self.attempts.append(host)
        behaviour = self.behaviour.get(host, 200)
        if isinstance(behaviour, int):
            return reply_with(behaviour)
        if isinstance(behaviour, type):
            raise behaviour("injected")
        return await behaviour(request)

    async def start(self, hosts=("a", "b"), *, health=None, threshold=2, trials=1, **options):
        key, record = make_key(services=("demo",))
        options.setdefault("rate_limit", UNLIMITED)
        self.app = create_app({"demo": {
            "instances": [f"http://{host}.test" for host in hosts],
            "health_check": health,
            "circuit_breaker": {"failure_threshold": threshold, "recovery_timeout": 30,
                                "half_open_max_requests": trials},
        }}, httpx.MockTransport(self.upstream), api_keys=[record], monotonic=self.clock, **options)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))
        self.backends = self.app.state.backend_pools["demo"].backends
        return await self.enterAsyncContext(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://gateway.test",
            headers={"X-API-Key": key},
        ))

    @property
    def states(self):
        return [backend.breaker.state for backend in self.backends]


class RoutingTests(BreakerTestCase):
    async def test_open_circuit_is_skipped_and_the_alternative_serves(self):
        client = await self.start()
        self.behaviour["a.test"] = 503
        for _ in range(4):
            await client.get(PATH)
        self.assertEqual(self.states, [OPEN, CLOSED])
        self.assertTrue(self.backends[0].healthy)  # Circuit state is separate from health.
        self.attempts.clear()
        self.assertEqual([(await client.get(PATH)).status_code for _ in range(4)], [200] * 4)
        self.assertEqual(self.attempts, ["b.test"] * 4)

    async def test_all_circuits_open_rejects_without_reading_the_body_or_sending(self):
        client = await self.start()
        self.behaviour = {"a.test": 502, "b.test": 504}
        for _ in range(4):
            await client.get(PATH)
        self.attempts.clear()

        async def body():
            self.fail("No instance can take this body")
            yield b""

        self.clock.advance(12)
        response = await client.post(PATH, content=body())
        self.assertEqual((response.status_code, response.json()), (503, {"detail": "Upstream circuit open"}))
        self.assertEqual(response.headers["retry-after"], "18")
        self.assertIn("x-ratelimit-remaining", response.headers)
        self.assertEqual(self.attempts, [])

    async def test_client_errors_and_plain_500_do_not_open_the_circuit(self):
        client = await self.start(("a",))
        for status in (400, 401, 403, 404, 409, 422, 429, 500, 501):
            self.behaviour["a.test"] = status
            with self.subTest(status=status):
                for _ in range(3):
                    self.assertEqual((await client.get(PATH)).status_code, status)
                self.assertEqual(self.states, [CLOSED])

    async def test_infrastructure_failures_open_the_circuit(self):
        for failure in (502, 503, 504, httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout,
                        httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError):
            with self.subTest(failure=failure):
                client = await self.start(("a",))
                self.behaviour["a.test"] = failure
                for _ in range(2):
                    await client.post(PATH)
                self.assertEqual(self.states, [OPEN])

    async def test_gateway_local_errors_are_neutral(self):
        client = await self.start(("a",), threshold=1)
        for failure in (httpx.PoolTimeout, httpx.LocalProtocolError):
            self.behaviour["a.test"] = failure
            with self.subTest(failure=failure):
                await client.get(PATH)
                self.assertEqual(self.states, [CLOSED])

    async def test_oversized_reply_is_neutral_but_a_bad_status_still_counts(self):
        async def huge(request):
            return httpx.Response(int(request.url.params["status"]), stream=httpx.ByteStream(b""),
                                  headers={"Content-Length": "99999999"})

        client = await self.start(("a",), threshold=1)
        self.behaviour["a.test"] = huge
        self.assertEqual((await client.get(f"{PATH}?status=200")).status_code, 502)
        self.assertEqual(self.states, [CLOSED])
        self.assertEqual((await client.get(f"{PATH}?status=503")).status_code, 502)
        self.assertEqual(self.states, [OPEN])

    async def test_failover_after_connect_failure_counts_once_and_stops_retrying_when_open(self):
        client = await self.start(store=MemoryStore(FakeClock()), rate_limit=RateLimit(10, 1))
        self.behaviour["a.test"] = httpx.ConnectError
        remaining = []
        for _ in range(6):
            response = await client.get(PATH)
            self.assertEqual(response.status_code, 200)
            remaining.append(int(response.headers["x-ratelimit-remaining"]))
        self.assertEqual(remaining, [9, 8, 7, 6, 5, 4])  # One token each, failover or not.
        self.assertEqual(self.attempts.count("a.test"), 2)
        self.assertEqual(self.states, [OPEN, CLOSED])

    async def test_writes_are_never_replayed_around_a_failing_circuit(self):
        client = await self.start(threshold=1)
        self.behaviour["a.test"] = httpx.ConnectError
        self.assertEqual((await client.post(PATH, content=b"data")).status_code, 502)
        self.assertEqual(self.attempts, ["a.test"])

    async def test_authentication_comes_before_circuit_state(self):
        client = await self.start(("a",), threshold=1)
        self.behaviour["a.test"] = 503
        await client.get(PATH)
        self.assertEqual((await client.get(PATH, headers={"X-API-Key": "wrong"})).status_code, 401)


class RecoveryTests(BreakerTestCase):
    async def test_recovers_through_one_successful_trial(self):
        client = await self.start(("a",))
        self.behaviour["a.test"] = 503
        for _ in range(2):
            await client.get(PATH)
        self.behaviour["a.test"] = 200
        self.assertEqual((await client.get(PATH)).status_code, 503)  # Still waiting out the timeout.
        self.clock.advance(30)
        self.assertEqual((await client.get(PATH)).status_code, 200)
        self.assertEqual(self.states, [CLOSED])
        self.assertEqual(len(self.attempts), 3)

    async def test_concurrent_requests_send_only_the_allowed_trials(self):
        for trials in (1, 3):
            with self.subTest(trials=trials):
                client = await self.start(("a",), threshold=1, trials=trials)
                self.behaviour["a.test"] = 503
                await client.get(PATH)
                release = asyncio.Event()

                async def held(request):
                    await release.wait()
                    return reply_with(200)

                self.behaviour["a.test"] = held
                self.attempts.clear()
                self.clock.advance(30)
                pending = [asyncio.create_task(client.get(PATH)) for _ in range(8)]
                async with asyncio.timeout(3):
                    while sum(task.done() for task in pending) < 8 - trials:
                        await asyncio.sleep(0.01)
                self.assertEqual((len(self.attempts), self.states), (trials, [HALF_OPEN]))
                release.set()
                statuses = sorted([(await task).status_code for task in pending])
                self.assertEqual(statuses, [200] * trials + [503] * (8 - trials))
                self.assertEqual(self.states, [CLOSED])

    async def test_cancelled_trial_frees_its_place(self):
        client = await self.start(("a",), threshold=1)
        self.behaviour["a.test"] = 503
        await client.get(PATH)
        started = asyncio.Event()

        async def stalled(request):
            started.set()
            await asyncio.Event().wait()

        self.behaviour["a.test"] = stalled
        self.clock.advance(30)
        task = asyncio.create_task(client.get(PATH))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        breaker = self.backends[0].breaker
        self.assertEqual((breaker.state, breaker.trials, self.backends[0].active_requests), (HALF_OPEN, 0, 0))

    async def test_total_deadline_counts_as_a_failure(self):
        async def stalled(request):
            await asyncio.Event().wait()

        client = await self.start(("a",), threshold=1)
        self.behaviour["a.test"] = stalled
        with patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.1):
            self.assertEqual((await client.get(PATH)).status_code, 504)
        self.assertEqual(self.states, [OPEN])

    async def test_an_alternate_left_little_time_is_not_blamed(self):
        async def slow_refusal(request):
            await asyncio.sleep(0.3)
            raise httpx.ConnectError("refused late")

        async def stalled(request):
            await asyncio.Event().wait()

        client = await self.start(threshold=1)
        self.behaviour = {"a.test": slow_refusal, "b.test": stalled}
        with patch("gateforge.proxy.UPSTREAM_DEADLINE", 0.4):
            self.assertEqual((await client.get(PATH)).status_code, 504)
        self.assertEqual(self.states, [OPEN, CLOSED])


class HealthInteractionTests(BreakerTestCase):
    async def wait_until(self, predicate):
        async with asyncio.timeout(3):
            while not predicate():
                await asyncio.sleep(0.01)

    async def test_passing_probes_neither_close_nor_bypass_an_open_circuit(self):
        client = await self.start(("a",), health={"interval": 0.1, "failure_threshold": 100}, threshold=1)
        self.behaviour["a.test"] = 503
        await client.get(PATH)
        probes = self.app.state.metrics.events["health_checks_total"]
        await self.wait_until(lambda: probes["demo", "backend-1", "success"] >= 3)
        self.assertEqual((self.backends[0].healthy, self.states), (True, [OPEN]))
        self.assertEqual((await client.get(PATH)).json(), {"detail": "Upstream circuit open"})

    async def test_unhealthy_instance_is_excluded_despite_a_closed_circuit(self):
        client = await self.start(("a",), health={"interval": 0.1, "failure_threshold": 1,
                                                  "recovery_threshold": 1}, threshold=5)
        self.ready = False
        await self.wait_until(lambda: not self.backends[0].healthy)
        self.assertEqual(self.states, [CLOSED])  # Probe failures never move the breaker.
        self.assertEqual((await client.get(PATH)).json(), {"detail": "No healthy upstream instances"})
        self.ready = True
        await self.wait_until(lambda: self.backends[0].healthy)
        self.assertEqual((await client.get(PATH)).status_code, 200)

    async def test_breaker_catches_an_instance_that_flaps_between_probes(self):
        client = await self.start(("a",), health={"interval": 0.1, "failure_threshold": 2,
                                                  "recovery_threshold": 1}, threshold=4)
        self.behaviour["a.test"] = 503
        for _ in range(2):
            await client.get(PATH)
        self.assertFalse(self.backends[0].healthy)  # Passive health reacts first,
        await self.wait_until(lambda: self.backends[0].healthy)  # probes restore it,
        for _ in range(2):
            await client.get(PATH)
        await self.wait_until(lambda: self.backends[0].healthy)
        self.assertEqual(self.states, [OPEN])  # and the breaker remembers all four failures.
