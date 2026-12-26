"""What request handlers read from ``app.state``, which Starlette leaves untyped."""

import asyncio
from collections.abc import Mapping
from typing import Protocol

import httpx

from gateforge.auth import Authenticator
from gateforge.balancing import BackendPool, ServiceConfig
from gateforge.cache import ResponseCache
from gateforge.metrics import WorkerMetrics
from gateforge.ratelimit import RateLimiter, RateLimitStore


class GatewayState(Protocol):
    """``create_app`` sets these. Keep the two in step."""

    upstreams: Mapping[str, ServiceConfig]
    authenticator: Authenticator
    started_at: float | None  # None until startup finishes, and again during shutdown.
    metrics: WorkerMetrics
    backend_pools: dict[str, BackendPool]
    cache: ResponseCache
    # Set during startup, so present only once it has run.
    client: httpx.AsyncClient
    limiter: RateLimiter
    rate_store: RateLimitStore
    proxy_slots: asyncio.Semaphore
