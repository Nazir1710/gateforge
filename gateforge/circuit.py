"""Per-instance, per-worker circuit breaker.

Only real traffic moves a breaker; health probes never do. Every transition happens
between awaits on one event loop, so no lock is needed.
"""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal

from gateforge.observability import safely

# "disabled" is only reported, for an instance without a breaker.
CircuitState = Literal["disabled", "closed", "open", "half_open"]
CLOSED: CircuitState = "closed"
OPEN: CircuitState = "open"
HALF_OPEN: CircuitState = "half_open"


@dataclass(frozen=True)
class CircuitConfig:
    failure_threshold: int = 5
    recovery_timeout: float = 30
    half_open_max_requests: int = 1
    failure_statuses: frozenset[int] = frozenset({502, 503, 504})


class Permit:
    """Permission for one attempt. The first reported outcome counts; none means neutral."""

    def __init__(self, breaker: "CircuitBreaker", generation: int):
        self._breaker = breaker
        self.generation = generation
        self.reported = False

    def success(self) -> None:
        self._report(True)

    def failure(self) -> None:
        self._report(False)

    def _report(self, success: bool) -> None:
        if not self.reported:
            self.reported = True
            self._breaker.record(self.generation, success)


class CircuitBreaker:
    """Without a config the breaker is disabled and always closed."""

    def __init__(self, config: CircuitConfig | None, clock: Callable[[], float]):
        self.config = config
        self._clock = clock
        self.state: CircuitState = CLOSED
        self.failures = 0
        self.trials = 0
        # Bumped on every transition so results from an earlier state are ignored.
        self.generation = 0
        self._opened_at = 0.0
        self.on_transition: Callable[[str, str], None] | None = None

    def available(self) -> bool:
        """Whether an attempt may start now. Has no side effects."""
        if self.state == CLOSED:
            return True
        if self.state == OPEN:
            return self.retry_after() == 0
        return self.trials < self.config.half_open_max_requests

    def retry_after(self) -> float:
        if self.state != OPEN:
            return 0
        return max(0.0, self._opened_at + self.config.recovery_timeout - self._clock())

    @contextmanager
    def permit(self) -> Iterator[Permit]:
        """Call only after available(), with no await in between."""
        if not self.available():
            raise RuntimeError("Circuit is not accepting requests")
        if self.state == OPEN:
            self._transition(HALF_OPEN)
        trial = self.state == HALF_OPEN
        if trial:
            self.trials += 1
        permit = Permit(self, self.generation)
        try:
            yield permit
        finally:
            # A cancelled or inconclusive trial gives its place back.
            if trial and not permit.reported and permit.generation == self.generation:
                self.trials -= 1

    def record(self, generation: int, success: bool) -> None:
        if self.config is None or generation != self.generation:
            return
        if self.state == HALF_OPEN:
            self._transition(CLOSED if success else OPEN)
        elif success:
            self.failures = 0
        else:
            self.failures += 1
            if self.failures >= self.config.failure_threshold:
                self._transition(OPEN)

    def _transition(self, state: CircuitState) -> None:
        previous = self.state
        self.state = state
        self.generation += 1
        self.failures = 0
        self.trials = 0
        if state == OPEN:
            self._opened_at = self._clock()
        if self.on_transition is not None:
            safely(self.on_transition, previous, state)
