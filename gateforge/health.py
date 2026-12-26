"""Private active probes with a bounded, lifespan-owned task set."""

import asyncio
import logging
from random import uniform
from collections.abc import Iterable
from contextlib import asynccontextmanager

import httpx

from gateforge.balancing import Backend
from gateforge.config import upstream_url
from gateforge.observability import safely

MAX_CONCURRENT_PROBES = 8

logger = logging.getLogger(__name__)


def probe_delay(interval: float, jitter: float, *, initial: bool = False) -> float:
    if initial:
        return interval * uniform(0, jitter)
    return interval * (1 + uniform(-jitter, jitter))


async def probe_backend(client: httpx.AsyncClient, backend: Backend, slots: asyncio.Semaphore) -> None:
    policy = backend.health_check
    assert policy is not None
    url = upstream_url(backend.config.url, policy.path[1:])
    if policy.jitter:
        await asyncio.sleep(probe_delay(policy.interval, policy.jitter, initial=True))
    while True:
        async with slots:
            generation = backend.generation
            try:
                async with asyncio.timeout(policy.timeout):
                    # Check the status without buffering a body or following redirects.
                    async with client.stream("GET", url, headers={"Accept-Encoding": "identity"},
                                             timeout=policy.timeout) as reply:
                        success = reply.is_success
            except (TimeoutError, httpx.HTTPError):
                success = False
            except Exception as exc:
                # An escaping error would cancel every probe and the lifespan that owns the clients.
                safely(logger.warning, "Health probe failed unexpectedly (%s)", type(exc).__name__)
                success = False
            backend.observe(success, generation, probe=True)
            if backend.on_probe_result is not None:
                safely(backend.on_probe_result, success)
        await asyncio.sleep(probe_delay(policy.interval, policy.jitter))


@asynccontextmanager
async def monitor_health(client: httpx.AsyncClient, backends: Iterable[Backend]):
    slots = asyncio.Semaphore(MAX_CONCURRENT_PROBES)
    async with asyncio.TaskGroup() as group:
        tasks = [group.create_task(probe_backend(client, backend, slots), name="gateforge-health-check")
                 for backend in backends if backend.health_check is not None]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
