"""FastAPI routes, dependency wiring and application lifecycle."""

import asyncio
import logging
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import APIRouter, FastAPI, Request, Security
from fastapi.security import APIKeyHeader

from gateforge import __version__
from gateforge.access import ProxyRoute
from gateforge.auth import KEY_HEADER, Authenticator
from gateforge.balancing import BackendPool
from gateforge.config import (
    StoreSettings, load_api_keys, load_rate_limit, load_routes, load_service_rate_limits,
    load_store_settings, make_rate_limit,
)
from gateforge.health import MAX_CONCURRENT_PROBES, monitor_health
from gateforge.memory_store import MemoryStore
from gateforge.proxy import MAX_IN_FLIGHT, METHODS, create_client, forward
from gateforge.ratelimit import RateLimit, RateLimiter, RateLimitStore

logger = logging.getLogger(__name__)

# Enforcement lives in ProxyRoute. This declares the header in OpenAPI and /docs.
api_key_scheme = APIKeyHeader(name=KEY_HEADER, auto_error=False)
ACCESS_RESPONSES = {
    401: {"description": "Missing, invalid, expired or revoked API key"},
    403: {"description": "The key may not call this service"},
    429: {"description": "Rate limit exceeded; see Retry-After"},
    503: {"description": "Gateway busy, rate limiter unavailable or no healthy upstream instances"},
}


def create_store(settings: StoreSettings) -> RateLimitStore:
    if settings.backend == "memory":
        return MemoryStore()
    try:
        from gateforge.redis_store import RedisStore
    except ImportError as exc:
        raise RuntimeError("The Redis backend needs: pip install 'gateforge[redis]'") from exc
    return RedisStore(settings.redis_url)


def create_app(
    routes: dict[str, object] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    health_transport: httpx.AsyncBaseTransport | None = None,
    api_keys: list[dict] | None = None,
    rate_limit: RateLimit | None = None,
    service_rate_limits: dict[str, dict] | None = None,
    store: RateLimitStore | None = None,
    clock: Callable[[], float] = time.time,
) -> FastAPI:
    """Arguments override the environment.

    ``clock`` is the wall clock used for key expiry. An injected ``store`` is closed by
    its creator. Tests can pass a separate ``health_transport`` for active probes.
    """
    upstreams = load_routes(routes)
    authenticator = Authenticator(load_api_keys(api_keys), clock)
    default_limit = (load_rate_limit() if rate_limit is None else
                     make_rate_limit(rate_limit.capacity, rate_limit.refill_rate))
    service_limits = load_service_rate_limits(upstreams, service_rate_limits)
    store_settings = None if store is not None else load_store_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not len(authenticator):
            logger.warning("No API keys configured: every proxy request will be rejected")
        active_store = store if store_settings is None else create_store(store_settings)
        try:
            async with AsyncExitStack() as stack:
                client = await stack.enter_async_context(create_client(transport))
                app.state.client = client
                app.state.proxy_slots = asyncio.Semaphore(MAX_IN_FLIGHT)
                app.state.limiter = RateLimiter(active_store, default_limit, service_limits)
                app.state.backend_pools = {name: BackendPool(config) for name, config in upstreams.items()}
                monitored = [backend for pool in app.state.backend_pools.values()
                             for backend in pool.backends if backend.health_check is not None]
                if monitored:
                    if transport is not None and (health_transport is None or health_transport is transport):
                        probe_client = client
                    else:
                        # The normal probe pool cannot take sockets from foreground traffic.
                        probe_client = await stack.enter_async_context(
                            create_client(health_transport, max_connections=MAX_CONCURRENT_PROBES))
                    await stack.enter_async_context(monitor_health(probe_client, monitored))
                yield
        finally:
            if store_settings is not None:
                await active_store.aclose()

    app = FastAPI(title="GateForge", version=__version__, lifespan=lifespan)
    app.state.upstreams = upstreams
    app.state.authenticator = authenticator

    @app.get("/health")
    async def health():
        return {"status": "ok", "version": __version__}

    async def proxy(request: Request, service: str, path: str):
        return await forward(request, request.app.state.backend_pools[service], path)

    router = APIRouter(route_class=ProxyRoute)
    for method in METHODS:
        # A separate route gives each method a distinct OpenAPI operation ID.
        name = "proxy" if method == "GET" else f"proxy_{method.lower()}"
        router.add_api_route(
            "/proxy/{service}/{path:path}", proxy, methods=[method], name=name,
            dependencies=[Security(api_key_scheme)], responses=ACCESS_RESPONSES,
        )
    app.include_router(router)
    return app


app = create_app()
