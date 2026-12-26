"""Circuit breaker state transitions, with controlled time."""

import unittest

from support import FakeClock

from gateforge.circuit import CLOSED, HALF_OPEN, OPEN, CircuitBreaker, CircuitConfig
from gateforge.config import load_routes


def fail(breaker):
    with breaker.permit() as permit:
        permit.failure()


def succeed(breaker):
    with breaker.permit() as permit:
        permit.success()


class CircuitBreakerTests(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.breaker = CircuitBreaker(CircuitConfig(failure_threshold=3, recovery_timeout=10), self.clock)

    def trip(self):
        for _ in range(self.breaker.config.failure_threshold):
            fail(self.breaker)

    def test_opens_only_after_consecutive_failures(self):
        for _ in range(3):  # A success in between restarts the count.
            fail(self.breaker)
            fail(self.breaker)
            succeed(self.breaker)
        self.assertEqual(self.breaker.state, CLOSED)
        self.trip()
        self.assertEqual((self.breaker.state, self.breaker.available()), (OPEN, False))

    def test_open_rejects_until_the_recovery_timeout(self):
        self.trip()
        self.clock.advance(9.5)
        self.assertEqual((self.breaker.available(), self.breaker.retry_after()), (False, 0.5))
        with self.assertRaises(RuntimeError), self.breaker.permit():
            self.fail("An open circuit must not grant a permit")
        self.clock.advance(0.5)
        self.assertTrue(self.breaker.available())
        self.assertEqual(self.breaker.state, OPEN)  # Asking has no side effect.

    def test_successful_trial_closes_and_resets_the_count(self):
        self.trip()
        self.clock.advance(10)
        with self.breaker.permit() as trial:
            self.assertEqual(self.breaker.state, HALF_OPEN)
            self.assertFalse(self.breaker.available())
            trial.success()
        self.assertEqual((self.breaker.state, self.breaker.failures), (CLOSED, 0))
        fail(self.breaker)
        self.assertEqual(self.breaker.state, CLOSED)

    def test_failed_trial_reopens_with_a_fresh_timer(self):
        self.trip()
        self.clock.advance(25)
        fail(self.breaker)
        self.assertEqual((self.breaker.state, self.breaker.retry_after()), (OPEN, 10))

    def test_trial_limit_is_enforced(self):
        self.breaker = CircuitBreaker(CircuitConfig(1, 10, half_open_max_requests=2), self.clock)
        self.trip()
        self.clock.advance(10)
        with self.breaker.permit(), self.breaker.permit():
            self.assertFalse(self.breaker.available())

    def test_inconclusive_trial_releases_its_place(self):
        self.trip()
        self.clock.advance(10)
        with self.assertRaises(KeyboardInterrupt), self.breaker.permit():
            raise KeyboardInterrupt
        self.assertEqual((self.breaker.state, self.breaker.trials), (HALF_OPEN, 0))
        self.assertTrue(self.breaker.available())

    def test_results_from_an_earlier_state_are_ignored(self):
        with self.breaker.permit() as slow_success, self.breaker.permit() as slow_failure:
            self.trip()
            slow_success.success()  # Started while closed; must not close the circuit.
            self.assertEqual(self.breaker.state, OPEN)
            self.clock.advance(10)
            with self.breaker.permit() as trial:
                slow_failure.failure()  # Nor may it end the trial.
                self.assertEqual(self.breaker.state, HALF_OPEN)
                trial.success()
        self.assertEqual((self.breaker.state, self.breaker.failures), (CLOSED, 0))

    def test_only_the_first_report_of_a_permit_counts(self):
        with self.breaker.permit() as permit:
            permit.failure()
            permit.success()
        self.assertEqual(self.breaker.failures, 1)

    def test_disabled_breaker_never_opens(self):
        breaker = CircuitBreaker(None, self.clock)
        for _ in range(50):
            fail(breaker)
        self.assertEqual((breaker.state, breaker.available()), (CLOSED, True))


class CircuitConfigTests(unittest.TestCase):
    def test_defaults_opt_out_and_legacy_routes(self):
        pool = {"instances": ["http://a.test"]}
        loaded = load_routes({"default": pool, "off": {**pool, "circuit_breaker": None},
                              "legacy": "http://a.test",
                              "tuned": {**pool, "circuit_breaker": {"failure_threshold": 1}}})
        self.assertEqual(loaded["default"].circuit_breaker, CircuitConfig())
        self.assertIsNone(loaded["off"].circuit_breaker)
        self.assertIsNone(loaded["legacy"].circuit_breaker)
        self.assertEqual(loaded["tuned"].circuit_breaker.failure_threshold, 1)

    def test_invalid_settings_fail(self):
        for settings in (False, [], {"unknown": 1}, {"failure_threshold": 0}, {"failure_threshold": True},
                         {"failure_threshold": 1.5}, {"recovery_timeout": 0}, {"recovery_timeout": "1"},
                         {"recovery_timeout": float("inf")}, {"half_open_max_requests": 0},
                         {"half_open_max_requests": 17}, {"failure_statuses": [403]},
                         {"failure_statuses": [True]}, {"failure_statuses": [600]}, {"failure_statuses": "500"}):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                load_routes({"demo": {"instances": ["http://a.test"], "circuit_breaker": settings}})
