import asyncio
import unittest

from gateforge.balancing import BackendPool
from gateforge.config import parse_service


def make_pool(strategy="round_robin"):
    return BackendPool(parse_service({
        "instances": [{"url": "http://first.test", "weight": 5},
                      {"url": "http://second.test", "weight": 2}, "http://third.test"],
        "strategy": strategy,
        "health_check": {"failure_threshold": 2, "recovery_threshold": 2},
    }))


def choose(pool, *, exclude=None):
    with pool.lease(exclude=exclude) as backend:
        return backend


class SelectionTests(unittest.TestCase):
    def test_round_robin_skips_unhealthy_backends_and_wraps(self):
        pool = make_pool()
        first, second, third = pool.backends
        self.assertEqual([choose(pool) for _ in range(5)], [first, second, third, first, second])
        third.observe(False, 0)
        third.observe(False, 0)
        self.assertEqual([choose(pool) for _ in range(4)], [first, second, first, second])
        third.observe(True, 1, probe=True)
        third.observe(True, 1, probe=True)
        self.assertIs(choose(pool), third)

    def test_smooth_weighting_uses_configured_proportions(self):
        pool = make_pool("weighted_round_robin")
        cycle = [choose(pool).index for _ in range(8)]
        self.assertEqual(cycle, [0, 1, 0, 0, 2, 0, 1, 0])
        self.assertEqual([choose(pool).index for _ in range(8)], cycle)
        first = pool.backends[0]
        first.observe(False, 0, probe=True)
        first.observe(False, 0, probe=True)
        self.assertCountEqual([choose(pool).index for _ in range(6)], [1, 1, 2, 1, 1, 2])

    def test_least_active_uses_inflight_requests_then_rotates_ties(self):
        pool = make_pool("least_active")
        first, second, third = pool.backends
        with pool.lease() as slow:
            self.assertIs(slow, first)
            self.assertEqual([choose(pool) for _ in range(4)], [second, third, second, third])
            self.assertEqual(first.active_requests, 1)
        self.assertEqual(first.active_requests, 0)
        self.assertIs(choose(pool), first)

    def test_health_thresholds_and_stale_observations(self):
        pool = make_pool()
        backend = pool.backends[0]
        backend.observe(False, 0)
        backend.observe(True, 0)
        backend.observe(False, 0, probe=True)
        self.assertTrue(backend.healthy)
        backend.observe(False, 0)
        self.assertFalse(backend.healthy)
        backend.observe(True, 0, probe=True)  # Started before the backend changed state.
        backend.observe(True, 1)  # Passive success cannot restore a backend.
        backend.observe(True, 1, probe=True)
        self.assertFalse(backend.healthy)
        backend.observe(False, 1, probe=True)
        backend.observe(True, 1, probe=True)
        backend.observe(True, 1, probe=True)
        self.assertTrue(backend.healthy)
        backend.observe(False, 1, probe=True)
        self.assertEqual(backend.consecutive_failures, 0)


class ConcurrentSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_parallel_leases_and_cancellation_release_active_counts(self):
        pool = make_pool("least_active")
        ready, release = asyncio.Event(), asyncio.Event()
        selected = []

        async def hold():
            with pool.lease() as backend:
                selected.append(backend.index)
                if len(selected) == 12:
                    ready.set()
                await release.wait()

        tasks = [asyncio.create_task(hold()) for _ in range(12)]
        try:
            await asyncio.wait_for(ready.wait(), timeout=2)
            self.assertEqual(selected, [0, 1, 2] * 4)
            self.assertEqual([item.active_requests for item in pool.backends], [4, 4, 4])
            tasks[0].cancel()
            with self.assertRaises(asyncio.CancelledError):
                await tasks[0]
            self.assertEqual([item.active_requests for item in pool.backends], [3, 4, 4])
            self.assertIs(choose(pool), pool.backends[0])
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.assertEqual([item.active_requests for item in pool.backends], [0, 0, 0])
        self.assertEqual([item.request_attempts for item in pool.backends], [5, 4, 4])
