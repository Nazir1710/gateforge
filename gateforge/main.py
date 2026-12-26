"""FastAPI routes, dependency wiring and application lifecycle."""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from contextlib import AsyncExitStack, asynccontextmanager
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, FastAPI, Request, Security
from fastapi.security import APIKeyHeader

from gateforge import __version__, admin
from gateforge.access import ProxyRoute
from gateforge.auth import KEY_HEADER, Authenticator
from gateforge.balancing import BackendPool, ServiceConfig
from gateforge.cache import CacheStore, ResponseCache
from gateforge.config import (
    CacheSettings, StoreSettings, load_api_keys, load_cache_settings, load_rate_limit, load_routes,
    load_service_rate_limits, load_store_settings, make_rate_limit,
)
from gateforge.health import MAX_CONCURRENT_PROBES, monitor_health
from gateforge.memory_cache import MemoryCache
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
    503: {"description": "Gateway busy, rate limiter unavailable or no upstream instance to try"},
}


def create_store(settings: StoreSettings) -> RateLimitStore:
    if settings.backend == "memory":
        return MemoryStore()
    try:
        from gateforge.redis_store import RedisStore
    except ImportError as exc:
        raise RuntimeError("The Redis backend needs: pip install 'gateforge[redis]'") from exc
    return RedisStore(settings.redis_url)


def create_cache_store(settings: CacheSettings, monotonic: Callable[[], float]) -> CacheStore:
    if settings.backend == "memory":
        return MemoryCache(settings.max_bytes, monotonic)
    try:
        from gateforge.redis_cache import RedisCache
    except ImportError as exc:
        raise RuntimeError("The Redis backend needs: pip install 'gateforge[redis]'") from exc
    return RedisCache(settings.redis_url)


def cache_fingerprint(config: ServiceConfig) -> str:
    # Part of every key, so changing a service's upstreams cannot serve the old ones' replies.
    return json.dumps(sorted(str(instance.url) for instance in config.instances))


def same_redis_server(first: str, second: str) -> bool:
    """A heuristic on the address. A different database number is still the same memory."""
    a, b = urlsplit(first), urlsplit(second)
    if a.hostname is None:  # Unix sockets are identified by path.
        return b.hostname is None and a.path == b.path
    return (a.hostname, a.port or 6379) == (b.hostname, b.port or 6379)


def create_app(
    routes: dict[str, object] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    health_transport: httpx.AsyncBaseTransport | None = None,
    api_keys: list[dict] | None = None,
    rate_limit: RateLimit | None = None,
    service_rate_limits: dict[str, dict] | None = None,
    store: RateLimitStore | None = None,
    cache_store: CacheStore | None = None,
    clock: Callable[[], float] = time.time,
    monotonic: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Arguments override the environment.

    ``clock`` is the wall clock used for key expiry and cache ages; ``monotonic`` times
    circuit recovery and in-memory cache expiry. An injected ``store`` or ``cache_store``
    is closed by its creator. Tests can pass a separate ``health_transport`` for probes.
    """
    upstreams = load_routes(routes)
    authenticator = Authenticator(load_api_keys(api_keys), clock)
    default_limit = (load_rate_limit() if rate_limit is None else
                     make_rate_limit(rate_limit.capacity, rate_limit.refill_rate))
    service_limits = load_service_rate_limits(upstreams, service_rate_limits)
    store_settings = None if store is not None else load_store_settings()
    cache_settings = None if cache_store is not None else load_cache_settings()
    cached = {name: (config.cache, cache_fingerprint(config))
              for name, config in upstreams.items() if config.cache is not None}
    if (cached and store_settings is not None and cache_settings is not None
            and store_settings.redis_url and cache_settings.redis_url
            and same_redis_server(store_settings.redis_url, cache_settings.redis_url)):
        logger.warning("The cache and rate limiter share a Redis server: a full cache can block all requests")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if not len(authenticator):
            logger.warning("No API keys configured: every proxy request will be rejected")
        # Exits run in reverse: probes stop first, then HTTP clients, then the stores close.
        async with AsyncExitStack() as stack:
            active_store = store
            if store_settings is not None:
                active_store = create_store(store_settings)
                stack.push_async_callback(active_store.aclose)
            active_cache = cache_store
            if cached and cache_settings is not None:
                active_cache = create_cache_store(cache_settings, monotonic)
                stack.push_async_callback(active_cache.aclose)
            app.state.cache = ResponseCache(active_cache, cached, clock)

            client = await stack.enter_async_context(create_client(transport))
            app.state.client = client
            app.state.proxy_slots = asyncio.Semaphore(MAX_IN_FLIGHT)
            app.state.limiter = RateLimiter(active_store, default_limit, service_limits)
            app.state.backend_pools = {name: BackendPool(config, monotonic)
                                       for name, config in upstreams.items()}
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

    app = FastAPI(title="GateForge", version=__version__, lifespan=lifespan)
    app.state.upstreams = upstreams
    app.state.authenticator = authenticator

    @app.get("/health")
    async def health():
        return {"status": "ok", "version": __version__}

    async def proxy(request: Request, service: str, path: str):
        return await forward(request, request.app.state.backend_pools[service], path,
                             service=service, cache=request.app.state.cache)

    router = APIRouter(route_class=ProxyRoute)
    for method in METHODS:
        # A separate route gives each method a distinct OpenAPI operation ID.
        name = "proxy" if method == "GET" else f"proxy_{method.lower()}"
        router.add_api_route(
            "/proxy/{service}/{path:path}", proxy, methods=[method], name=name,
            dependencies=[Security(api_key_scheme)], responses=ACCESS_RESPONSES,
        )
    app.include_router(router)
    app.include_router(admin.router)
    return app


app = create_app()
