"""Bounded HTTP forwarding between the ASGI server and configured upstreams."""

import asyncio
import math
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy

import httpx
from fastapi import HTTPException, Request, Response
from starlette.requests import ClientDisconnect

from gateforge.balancing import BackendPool
from gateforge.cache import STATUS_HEADER, CacheEntry, CachePlan, ResponseCache
from gateforge.cache_policy import response_lifetime
from gateforge.config import is_safe_relative_path, upstream_url
from gateforge.observability import REQUEST_ID, classify, context, metric

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 4 * 1024 * 1024
MAX_IN_FLIGHT = 16
BODY_DEADLINE = 10
UPSTREAM_DEADLINE = 15
SAFE_RETRY_METHODS = {"GET", "HEAD", "OPTIONS"}
SAFE_METHODS = SAFE_RETRY_METHODS
CONNECT_FAILURES = (httpx.ConnectError, httpx.ConnectTimeout)
PASSIVE_FAILURES = (httpx.NetworkError, httpx.RemoteProtocolError, httpx.ReadTimeout, httpx.WriteTimeout)
PASSIVE_FAILURE_STATUSES = {502, 503, 504}

HOP_HEADERS = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection",
}
CLIENT_HEADERS_TO_REPLACE = {
    b"accept-encoding", b"content-length", b"expect", b"forwarded", b"host",
    b"x-real-ip", b"x-original-url", b"x-original-uri", b"x-rewrite-url",
    # The gateway credential stops here and is never disclosed to an upstream.
    b"x-api-key", REQUEST_ID,
}


def create_client(transport: httpx.AsyncBaseTransport | None = None, *,
                  max_connections: int = MAX_IN_FLIGHT) -> httpx.AsyncClient:
    client = httpx.AsyncClient(
        # Forward each caller's Cookie and upstream Set-Cookie without retaining session state.
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
        timeout=httpx.Timeout(10, connect=3, pool=2),
        limits=httpx.Limits(max_connections=max_connections, max_keepalive_connections=max_connections),
        follow_redirects=False,
        trust_env=False,
        transport=transport,
    )
    client.headers.clear()
    return client


def filter_headers(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    """Remove hop-by-hop fields and all header names nominated by Connection."""
    nominated = {
        item.strip().lower()
        for key, value in headers if key.lower() == b"connection"
        for item in value.split(b",")
    }
    blocked = HOP_HEADERS | nominated
    return [(key.lower(), value) for key, value in headers if key.lower() not in blocked]


def request_headers(request: Request) -> list[tuple[bytes, bytes]]:
    headers = [
        (key, value) for key, value in filter_headers(request.headers.raw)
        if key not in CLIENT_HEADERS_TO_REPLACE and not key.startswith(b"x-forwarded-")
    ]
    received_version = request.scope["http_version"].encode("ascii")
    return [*headers, (b"accept-encoding", b"identity"), (b"via", received_version + b" gateforge")]


def exceeds_content_length(value: bytes, limit: int) -> bool:
    if not value.isdigit():
        return False
    digits = value.lstrip(b"0")
    maximum = str(limit).encode("ascii")
    return (len(digits), digits) > (len(maximum), maximum)


async def read_body(request: Request) -> bytes:
    too_large = HTTPException(413, "Request too large")
    if exceeds_content_length(request.headers.get("content-length", "").encode("latin-1"), MAX_BODY):
        raise too_large

    body = bytearray()
    try:
        async with asyncio.timeout(BODY_DEADLINE):
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_BODY:
                    raise too_large
                body.extend(chunk)
    except TimeoutError as exc:
        raise HTTPException(408, "Request body timeout") from exc
    except ClientDisconnect as exc:
        raise HTTPException(400, "Client disconnected") from exc
    return bytes(body)


async def relay_response(method: str, upstream: httpx.Response) -> Response:
    status = upstream.status_code
    if status < 200:
        raise HTTPException(502, "Unsupported upstream response")

    headers = filter_headers(upstream.headers.raw)
    lengths = [value for key, value in headers if key == b"content-length"]
    # The downstream HTTP server owns these singleton fields. Preserve raw repeated fields elsewhere.
    headers = [(key, value) for key, value in headers
               if key not in {b"content-length", b"host", b"date", b"server", REQUEST_ID}]

    body = bytearray()
    if status not in {204, 205, 304} and method != "HEAD":
        too_large = HTTPException(502, "Upstream response too large")
        if any(exceeds_content_length(value, MAX_RESPONSE) for value in lengths):
            raise too_large
        # Relay wire bytes so Content-Encoding and the payload remain consistent.
        async for chunk in upstream.aiter_raw():
            if len(body) + len(chunk) > MAX_RESPONSE:
                raise too_large
            body.extend(chunk)

    response = Response(bytes(body), status_code=status)
    if (method == "HEAD" or status == 304) and status not in {204, 205}:
        # The length describes the representation a GET would return, where supplied.
        if "content-length" in response.headers:
            del response.headers["content-length"]
        if len(lengths) == 1 and lengths[0].isdigit():
            headers.append((b"content-length", lengths[0]))
    response.raw_headers.extend(headers)
    return response


class UpstreamUnavailable(HTTPException):
    """No instance may be tried, so nothing was sent."""

    def __init__(self, pool: BackendPool):
        if not pool.has_healthy_backend():
            super().__init__(503, "No healthy upstream instances")
        else:
            wait = max(1, math.ceil(pool.retry_after()))
            super().__init__(503, "Upstream circuit open", headers={"Retry-After": str(wait)})


async def exchange(
    request: Request, pool: BackendPool, path: str, headers: list[tuple[bytes, bytes]],
    content: bytes, deadline: asyncio.Timeout, cache: ResponseCache, plan: CachePlan | None, service: str,
) -> tuple[Response, tuple[CacheEntry, float] | None]:
    """Ask one instance, or a second after a safe connection failure.

    Also returns what may be cached from the reply, if anything.
    """
    loop = asyncio.get_running_loop()
    can_retry = request.method in SAFE_RETRY_METHODS and not content
    failed_backend = None
    first_error = None
    while True:
        with pool.lease(exclude=failed_backend) as backend:
            if backend is None:
                if first_error is not None:
                    raise first_error
                raise UpstreamUnavailable(pool)
            # No await since selection, so the circuit still accepts this attempt.
            with backend.breaker.permit() as permit:
                generation = backend.generation
                try:
                    url = upstream_url(backend.config.url, path, request.scope["query_string"])
                except (httpx.InvalidURL, UnicodeError) as exc:
                    raise HTTPException(400, "Invalid upstream path or query") from exc
                received_headers = False
                started = loop.time()
                cacheable = None
                outcome = "local_error"
                alternate = failed_backend is not None
                observation = context(request.scope)
                if observation is not None:
                    observation.upstream = backend.identifier
                    observation.retries += int(alternate)
                if alternate:
                    metric(request.scope, "failover_total", service, "attempted")
                try:
                    async with request.app.state.client.stream(
                        request.method, url, headers=headers, content=content,
                        extensions={"trace": backend.trace},
                    ) as upstream:
                        received_headers = True
                        failed_status = upstream.status_code in PASSIVE_FAILURE_STATUSES
                        breaker_config = backend.breaker.config
                        if breaker_config is not None and upstream.status_code in breaker_config.failure_statuses:
                            permit.failure()
                        response = await relay_response(request.method, upstream)
                        # This name belongs to the gateway.
                        if STATUS_HEADER in response.headers:
                            del response.headers[STATUS_HEADER]
                        if plan is not None:
                            allowed = response_lifetime(upstream.status_code, upstream.headers.raw,
                                                        plan.config.ttl, cache.now())
                            if allowed is not None:
                                lifetime, age = allowed
                                cacheable = (cache.entry_from(response, age), lifetime)
                        outcome = "failure" if response.status_code >= 500 else "success"
                except CONNECT_FAILURES as exc:
                    outcome = "failure"
                    backend.observe(False, generation)
                    permit.failure()
                    if can_retry and failed_backend is None and not received_headers:
                        failed_backend, first_error = backend, exc
                        continue
                    raise
                except PASSIVE_FAILURES:
                    outcome = "failure"
                    backend.observe(False, generation)
                    permit.failure()
                    raise
                except asyncio.CancelledError:
                    # The shared deadline counts against an instance only if it had a fair
                    # share of it. A disconnect or shutdown says nothing about the instance.
                    if deadline.expired() and loop.time() - started >= UPSTREAM_DEADLINE / 2:
                        permit.failure()
                    outcome = "failure" if deadline.expired() else "cancelled"
                    raise
                finally:
                    metric(request.scope, "upstream_requests_total", service, backend.identifier, outcome)
                    if alternate:
                        metric(request.scope, "failover_total", service, "succeeded" if outcome == "success" else "failed")
                backend.observe(not failed_status, generation)
                permit.success()  # Ignored if a failure was already reported.
                return response, cacheable


async def forward(request: Request, pool: BackendPool, path: str, *,
                  service: str, cache: ResponseCache) -> Response:
    """Serve from the cache where allowed, otherwise from an upstream instance."""
    if not is_safe_relative_path(path):
        raise HTTPException(400, "Invalid upstream path")

    headers = request_headers(request)
    cached_service = cache.enabled(service)
    observation = context(request.scope)
    content = plan = lookup = None
    if cached_service:
        if observation is not None:
            observation.cache_status = "bypass"
        plan = cache.plan(service, client=request.state.client, method=request.method, path=path,
                          query=request.scope["query_string"], headers=request.headers.raw,
                          forwarded=headers)
        if plan is not None:
            content = await read_body(request)
            if content:  # A body that no header announced.
                cache.stats[service].bypasses += 1
                plan = None
            else:
                headers = plan.headers
                lookup = await cache.lookup(plan)
                if observation is not None and lookup is not None:
                    observation.cache_status = "hit" if lookup.entry is not None else "miss"
                # A fresh entry is served even when no instance is reachable.
                if lookup is not None and lookup.entry is not None:
                    return cache.respond(lookup.entry)

    if not pool.has_available_backend():
        classify(request.scope, "circuit_open" if pool.has_healthy_backend() else "no_healthy_upstream")
        raise UpstreamUnavailable(pool)
    if content is None:
        content = await read_body(request)

    # Set for writes until we learn the upstream cannot have applied them.
    may_have_written = cached_service and request.method not in SAFE_METHODS
    try:
        # One budget for waiting on another request, the attempt and any failover.
        async with asyncio.timeout(UPSTREAM_DEADLINE) as deadline:
            fetch = partial(exchange, request, pool, path, headers, content, deadline, cache,
                            plan if lookup is not None else None, service)
            if lookup is None:
                response, _ = await fetch()
            elif plan.policy.lookup:
                response = await cache.coalesce(plan, lookup, fetch)
            else:
                response = await cache.fetch(plan, lookup, fetch)
    except UpstreamUnavailable:
        classify(request.scope, "circuit_open" if pool.has_healthy_backend() else "no_healthy_upstream")
        may_have_written = False
        raise
    except httpx.PoolTimeout as exc:
        classify(request.scope, "upstream_pool_busy")
        may_have_written = False
        raise HTTPException(503, "Gateway busy") from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        classify(request.scope, "upstream_timeout")
        if isinstance(exc, httpx.ConnectTimeout):
            may_have_written = False
        raise HTTPException(504, "Upstream timeout") from exc
    except httpx.HTTPError as exc:
        classify(request.scope, "upstream_transport")
        if isinstance(exc, httpx.ConnectError):
            may_have_written = False
        raise HTTPException(502, "Upstream unavailable") from exc
    finally:
        # Before replying, so the writer reads its own write on the next request.
        if may_have_written:
            await cache.invalidate(service)

    if cached_service and response.headers.get(STATUS_HEADER) != "HIT":
        response.headers[STATUS_HEADER] = "MISS" if lookup is not None else "BYPASS"
    if observation is not None and cached_service:
        observation.cache_status = response.headers[STATUS_HEADER].lower()
    if response.status_code >= 500:
        classify(request.scope, "upstream_status")
    return response
