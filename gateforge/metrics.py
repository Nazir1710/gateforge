"""Bounded per-worker counters, histograms and Prometheus text exposition."""

from bisect import bisect_left
from collections import Counter, defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:  # Both modules import this one indirectly.
    from gateforge.balancing import BackendPool
    from gateforge.cache import CacheStats

# What the proxy accepts, in the order the Allow header and OpenAPI list them.
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30)
STATUS_CLASSES = ("1xx", "2xx", "3xx", "4xx", "5xx", "other")
CIRCUIT_STATES = ("disabled", "closed", "open", "half_open")

EVENTS = {
    "upstream_requests_total": ("Upstream attempts by outcome", ("service", "upstream", "result")),
    "auth_failures_total": ("Authentication and authorization rejections", ("surface", "reason")),
    "rate_limit_requests_total": ("Gateway rate limit decisions", ("service", "result")),
    "circuit_transitions_total": ("Upstream circuit transitions", ("service", "upstream", "from_state", "to_state")),
    "health_checks_total": ("Completed active health checks", ("service", "upstream", "result")),
    "failover_total": ("Alternate upstream attempt events", ("service", "result")),
    "redis_operation_failures_total": ("Redis operations that failed", ("store", "operation")),
}
DOMAINS = {
    "surface": {"proxy", "admin", "metrics"},
    "reason": {"invalid_key", "forbidden"},
    "result": {"success", "failure", "cancelled", "local_error", "allowed", "rejected", "unavailable",
               "attempted", "succeeded", "failed"},
    "from_state": CIRCUIT_STATES, "to_state": CIRCUIT_STATES,
    "store": {"rate_limit", "cache"},
    "operation": {"consume", "ping", "lookup", "put", "invalidate"},
}


@dataclass
class Histogram:
    buckets: list[int] = field(default_factory=lambda: [0] * (len(BUCKETS) + 1))
    count: int = 0
    seconds: float = 0

    def observe(self, seconds: float) -> None:
        self.buckets[bisect_left(BUCKETS, seconds)] += 1
        self.count += 1
        self.seconds += seconds


def status_class(status: int) -> str:
    return f"{status // 100}xx" if 100 <= status <= 599 else "other"


def escaped(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def sample(metric: str, names: tuple[str, ...], values: tuple[str, ...], number: int | float) -> str:
    labels = ",".join(f'{name}="{escaped(value)}"' for name, value in zip(names, values, strict=True))
    suffix = "{" + labels + "}" if names else ""
    return f"gateforge_{metric}{suffix} {number}"


class WorkerMetrics:
    def __init__(self, instances: dict[str, int]):
        self.instances = {service: frozenset(f"backend-{index + 1}" for index in range(count))
                          for service, count in instances.items()}
        self.started = 0
        self.active = 0
        self.responses: Counter[tuple[str, str, str]] = Counter()
        self.durations: defaultdict[str, Histogram] = defaultdict(Histogram)
        self.events: dict[str, Counter[tuple[str, ...]]] = {name: Counter() for name in EVENTS}

    def start_request(self) -> bool:
        self.started += 1
        self.active += 1
        return True

    def finish_request(self, service: str, method: str, status: int, elapsed: float) -> None:
        self.active -= 1
        service = service if service in self.instances else ""
        method = method if method in METHODS else "OTHER"
        self.responses[service, method, status_class(status)] += 1
        self.durations[service].observe(elapsed)

    def event(self, event: str, *values: str) -> None:
        _, labels = EVENTS[event]
        for label, value in zip(labels, values, strict=True):
            if label == "service" and value not in self.instances:
                return
            if label == "upstream" and value not in self.instances[values[0]]:
                return
            if label in DOMAINS and value not in DOMAINS[label]:
                return
        self.events[event][values] += 1

    def request_snapshot(self, service: str | None = None) -> dict:
        counts = dict.fromkeys(STATUS_CLASSES, 0)
        for (name, _, response_class), number in self.responses.items():
            if service is None or name == service:
                counts[response_class] += number
        return {"completed": sum(counts.values()), "errors": counts["5xx"], "status_classes": counts}

    def rate_snapshot(self, service: str | None = None) -> dict:
        return {result: sum(n for (name, outcome), n in self.events["rate_limit_requests_total"].items()
                            if outcome == result and (service is None or service == name))
                for result in ("allowed", "rejected", "unavailable")}

    def render(self, pools: Mapping[str, "BackendPool"], cache_stats: Mapping[str, "CacheStats"]) -> str:
        lines: list[str] = []

        def family(name, kind, help_text):
            lines.extend((f"# HELP gateforge_{name} {help_text}.", f"# TYPE gateforge_{name} {kind}"))

        def series(name, kind, help_text, labels, rows):
            family(name, kind, help_text)
            lines.extend(sample(name, labels, values, number) for values, number in rows)

        series("http_requests_started_total", "counter", "Incoming HTTP requests", (), [((), self.started)])
        series("http_active_requests", "gauge", "Incoming requests still active", (), [((), self.active)])
        series("http_requests_total", "counter", "Completed HTTP requests", ("service", "method", "status_class"),
               self.responses.items())
        family("http_request_duration_seconds", "histogram", "HTTP request duration in seconds")
        for service, histogram in self.durations.items():
            total = 0
            for bound, count in zip((*BUCKETS, "+Inf"), histogram.buckets, strict=True):
                total += count
                lines.append(sample("http_request_duration_seconds_bucket", ("service", "le"), (service, str(bound)), total))
            for suffix in ("count", "sum"):
                number = histogram.count if suffix == "count" else histogram.seconds
                lines.append(sample(f"http_request_duration_seconds_{suffix}", ("service",), (service,), number))
        for name, (description, labels) in EVENTS.items():
            series(name, "counter", description, labels, self.events[name].items())

        series("cache_requests_total", "counter", "Cache lookup and bypass decisions", ("service", "result"),
               (((service, outcome), getattr(stats, attr)) for service, stats in cache_stats.items()
                for outcome, attr in (("hit", "hits"), ("miss", "misses"), ("bypass", "bypasses"))))
        series("cache_operations_total", "counter", "Cache stores, coalesced responses and errors",
               ("service", "result"), (((service, attr), getattr(stats, attr)) for service, stats in cache_stats.items()
                                        for attr in ("stores", "coalesced", "errors")))
        backends = [(name, backend) for name, pool in pools.items() for backend in pool.backends]
        series("upstream_healthy", "gauge", "Whether an upstream is currently healthy", ("service", "upstream"),
               (((name, backend.identifier), int(backend.healthy)) for name, backend in backends))
        series("circuit_state", "gauge", "Current circuit state as a one-hot gauge", ("service", "upstream", "state"),
               (((name, backend.identifier, state), int(state == backend.circuit_state))
                for name, backend in backends for state in CIRCUIT_STATES))
        return "\n".join(lines) + "\n"
