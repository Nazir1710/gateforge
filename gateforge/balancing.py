"""Per-worker backend state and independently testable selection policies."""

import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Literal, Protocol

import httpx

from gateforge.cache_policy import CacheConfig
from gateforge.circuit import CircuitBreaker, CircuitConfig, CircuitState


StrategyName = Literal["round_robin", "weighted_round_robin", "least_active"]


@dataclass(frozen=True)
class InstanceConfig:
    url: httpx.URL
    weight: int = 1


@dataclass(frozen=True)
class HealthConfig:
    path: str = "/health"
    interval: float = 5
    timeout: float = 1
    failure_threshold: int = 2
    recovery_threshold: int = 2
    jitter: float = 0.2


@dataclass(frozen=True)
class ServiceConfig:
    instances: tuple[InstanceConfig, ...]
    strategy: StrategyName = "round_robin"
    health_check: HealthConfig | None = None
    circuit_breaker: CircuitConfig | None = None
    cache: CacheConfig | None = None


@dataclass(eq=False)
class Backend:
    index: int
    config: InstanceConfig
    health_check: HealthConfig | None
    breaker: CircuitBreaker
    healthy: bool = True
    generation: int = 0
    consecutive_failures: int = 0
    consecutive_successes: int = 0
    active_requests: int = 0
    request_attempts: int = 0
    tcp_connections_opened: int = 0
    tcp_connect_failures: int = 0
    on_probe_result: Callable[[bool], None] | None = None
    probe_succeeded: bool = False

    @property
    def identifier(self) -> str:
        return f"backend-{self.index + 1}"

    @property
    def circuit_state(self) -> CircuitState:
        return self.breaker.state if self.breaker.config is not None else "disabled"

    def observe(self, success: bool, generation: int, *, probe: bool = False) -> None:
        # A request or probe started before a state transition cannot undo it.
        if generation != self.generation:
            return
        if probe and success:
            self.probe_succeeded = True
        policy = self.health_check
        if self.healthy:
            self.consecutive_failures = 0 if success else self.consecutive_failures + 1
            if policy is not None and self.consecutive_failures >= policy.failure_threshold:
                self.healthy = False
                self.generation += 1
                self.consecutive_successes = 0
        elif probe and policy is not None:
            self.consecutive_successes = self.consecutive_successes + 1 if success else 0
            if self.consecutive_successes >= policy.recovery_threshold:
                self.healthy = True
                self.generation += 1
                self.consecutive_failures = 0
                self.consecutive_successes = 0

    async def trace(self, event: str, _info: dict) -> None:
        # HTTPX owns the sockets. Count connection events without inspecting the pool.
        if event == "connection.connect_tcp.complete":
            self.tcp_connections_opened += 1
        elif event == "connection.connect_tcp.failed":
            self.tcp_connect_failures += 1


class Strategy(Protocol):
    def choose(self, candidates: Sequence[Backend]) -> Backend: ...


class RoundRobin:
    def __init__(self, size: int):
        self.size = size
        self.next_index = 0

    def choose(self, candidates: Sequence[Backend]) -> Backend:
        backend = min(candidates, key=lambda item: (item.index - self.next_index) % self.size)
        self.next_index = (backend.index + 1) % self.size
        return backend


class WeightedRoundRobin:
    """Smooth weighted round robin using one running score per configured instance."""

    def __init__(self, size: int):
        self.scores = [0] * size
        self.generations = [0] * size

    def choose(self, candidates: Sequence[Backend]) -> Backend:
        total = 0
        for backend in candidates:
            index = backend.index
            if self.generations[index] != backend.generation:
                self.scores[index] = 0
                self.generations[index] = backend.generation
            self.scores[index] += backend.config.weight
            total += backend.config.weight
        chosen = max(candidates, key=lambda item: self.scores[item.index])
        self.scores[chosen.index] -= total
        return chosen


class LeastActive:
    def __init__(self, size: int):
        self.ties = RoundRobin(size)

    def choose(self, candidates: Sequence[Backend]) -> Backend:
        minimum = min(item.active_requests for item in candidates)
        return self.ties.choose([item for item in candidates if item.active_requests == minimum])


STRATEGIES = {
    "round_robin": RoundRobin,
    "weighted_round_robin": WeightedRoundRobin,
    "least_active": LeastActive,
}


class BackendPool:
    """Leases are selected, counted and released on the owning event loop."""

    def __init__(self, config: ServiceConfig, clock: Callable[[], float] = time.monotonic):
        self.backends = tuple(
            Backend(index, item, config.health_check, CircuitBreaker(config.circuit_breaker, clock))
            for index, item in enumerate(config.instances))
        self.strategy: Strategy = STRATEGIES[config.strategy](len(self.backends))

    def has_healthy_backend(self) -> bool:
        return any(backend.healthy for backend in self.backends)

    def _candidates(self, exclude: Backend | None = None) -> list[Backend]:
        # Health and circuit state are independent, and an instance needs both to be routable.
        return [backend for backend in self.backends
                if backend.healthy and backend.breaker.available() and backend is not exclude]

    def has_available_backend(self) -> bool:
        return bool(self._candidates())

    def has_ready_backend(self) -> bool:
        return any(item.health_check is None or item.probe_succeeded for item in self._candidates())

    def retry_after(self) -> float:
        """Seconds until a healthy instance's circuit may accept a trial."""
        return min((item.breaker.retry_after() for item in self.backends if item.healthy), default=0)

    @contextmanager
    def lease(self, *, exclude: Backend | None = None) -> Iterator[Backend | None]:
        candidates = self._candidates(exclude)
        if not candidates:
            yield None
            return
        # There is no await between selection and counting or during release.
        backend = self.strategy.choose(candidates)
        backend.active_requests += 1
        backend.request_attempts += 1
        try:
            yield backend
        finally:
            backend.active_requests -= 1
