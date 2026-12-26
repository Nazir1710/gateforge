"""Bounded HTTP forwarding between the ASGI server and configured upstreams."""

import asyncio
import math
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from typing import NamedTuple

import httpx
from fastapi import HTTPException, Request, Response
from starlette.requests import ClientDisconnect
from starlette.types import Scope

from gateforge.balancing import Backend, BackendPool
from gateforge.cache import STATUS_HEADER, Cacheable, CachePlan, Fetched, Lookup, ResponseCache
from gateforge.cache_policy import response_lifetime
from gateforge.circuit import Permit
from gateforge.config import is_safe_relative_path, upstream_url
from gateforge.observability import REQUEST_ID, classify, context, metric

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 4 * 1024 * 1024
MAX_IN_FLIGHT = 16
BODY_DEADLINE = 10
UPSTREAM_DEADLINE = 15
# Read-only by definition: they may be tried again and never invalidate.
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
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


# Failures after which the upstream cannot have applied a write.
NOT_SENT = (UpstreamUnavailable, httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def unavailable_category(pool: BackendPool) -> str:
    return "circuit_open" if pool.has_healthy_backend() else "no_healthy_upstream"


@dataclass(frozen=True)
class Forwarding:
    """What every attempt for one incoming request shares."""

    request: Request
    service: str
    path: str
    headers: list[tuple[bytes, bytes]]  # What to send upstream.
    content: bytes
    cache: ResponseCache
    plan: CachePlan | None  # Set only if the reply may be stored.
    deadline: asyncio.Timeout


@dataclass(frozen=True)
class Refused:
    """The connection failed before any reply, so another instance may be tried."""

    error: httpx.TransportError


async def read_reply(call: Forwarding, upstream: httpx.Response) -> Fetched:
    """Buffer the reply and decide what of it may be stored."""
    response = await relay_response(call.request.method, upstream)
    # This name belongs to the gateway.
    if STATUS_HEADER in response.headers:
        del response.headers[STATUS_HEADER]
    if call.plan is None:
        return Fetched(response)
    allowed = response_lifetime(upstream.status_code, upstream.headers.raw, call.plan.config.ttl, call.cache.now())
    if allowed is None:
        return Fetched(response)
    lifetime, age = allowed
    return Fetched(response, Cacheable(call.cache.entry_from(response, age), lifetime))


def note_selection(call: Forwarding, backend: Backend, alternate: bool) -> None:
    observation = context(call.request.scope)
    if observation is not None:
        observation.upstream = backend.identifier
        observation.retries += int(alternate)
    if alternate:
        metric(call.request.scope, "failover_total", call.service, "attempted")


def settle_cancellation(call: Forwarding, permit: Permit, elapsed: float) -> str:
    """Name the outcome of a cancelled attempt, blaming the instance only if fair."""
    if not call.deadline.expired():
        return "cancelled"  # A disconnect or shutdown says nothing about the instance.
    # The shared deadline counts against an instance only if it had a fair share of it.
    if elapsed >= UPSTREAM_DEADLINE / 2:
        permit.failure()
    return "failure"


async def attempt(call: Forwarding, backend: Backend, permit: Permit, *, alternate: bool) -> Fetched | Refused:
    """Send the request to one leased instance and record how it went."""
    request = call.request
    generation = backend.generation
    try:
        url = upstream_url(backend.config.url, call.path, request.scope["query_string"])
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise HTTPException(400, "Invalid upstream path or query") from exc
    note_selection(call, backend, alternate)
    loop = asyncio.get_running_loop()
    started = loop.time()
    received_headers = False
    outcome = "local_error"
    try:
        async with request.app.state.client.stream(
            request.method, url, headers=call.headers, content=call.content,
            extensions={"trace": backend.trace},
        ) as upstream:
            received_headers = True
            failed_status = upstream.status_code in PASSIVE_FAILURE_STATUSES
            breaker_config = backend.breaker.config
            if breaker_config is not None and upstream.status_code in breaker_config.failure_statuses:
                permit.failure()
            fetched = await read_reply(call, upstream)
            outcome = "failure" if fetched.response.status_code >= 500 else "success"
    except (*CONNECT_FAILURES, *PASSIVE_FAILURES) as exc:
        outcome = "failure"
        backend.observe(False, generation)
        permit.failure()
        if isinstance(exc, CONNECT_FAILURES) and not received_headers:
            return Refused(exc)
        raise
    except asyncio.CancelledError:
        outcome = settle_cancellation(call, permit, loop.time() - started)
        raise
    finally:
        metric(request.scope, "upstream_requests_total", call.service, backend.identifier, outcome)
        if alternate:
            metric(request.scope, "failover_total", call.service, "succeeded" if outcome == "success" else "failed")
    backend.observe(not failed_status, generation)
    permit.success()  # Ignored if a failure was already reported.
    return fetched


async def exchange(call: Forwarding, pool: BackendPool) -> Fetched:
    """Ask one instance, or a second after a safe connection failure."""
    can_retry = call.request.method in SAFE_METHODS and not call.content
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
                result = await attempt(call, backend, permit, alternate=failed_backend is not None)
                if isinstance(result, Fetched):
                    return result
                if not can_retry or failed_backend is not None:
                    raise result.error
                failed_backend, first_error = backend, result.error


class Consulted(NamedTuple):
    """What asking the cache settled, before any upstream is involved."""

    headers: list[tuple[bytes, bytes]]  # What to forward.
    content: bytes | None = None  # None: the body has not been read.
    plan: CachePlan | None = None
    lookup: Lookup | None = None  # None: the cache takes no further part.


async def consult_cache(request: Request, cache: ResponseCache, service: str, path: str,
                        headers: list[tuple[bytes, bytes]]) -> Consulted:
    """Decide whether the cache takes part in this request and, if so, look it up."""
    observation = context(request.scope)
    if observation is not None:
        observation.cache_status = "bypass"
    plan = cache.plan(service, client=request.state.client, method=request.method, path=path,
                      query=request.scope["query_string"], headers=request.headers.raw, forwarded=headers)
    if plan is None:
        return Consulted(headers)
    content = await read_body(request)
    if content:  # A body that no header announced.
        cache.stats[service].bypasses += 1
        return Consulted(headers, content)
    lookup = await cache.lookup(plan)
    if observation is not None and lookup is not None:
        observation.cache_status = "hit" if lookup.entry is not None else "miss"
    return Consulted(plan.headers, content, plan, lookup)


async def ask_upstream(call: Forwarding, pool: BackendPool, lookup: Lookup | None) -> Response:
    """Exchange with the upstream, filling the cache where it takes part."""
    fetch = partial(exchange, call, pool)
    if call.plan is None or lookup is None:
        return (await fetch()).response
    if call.plan.policy.lookup:
        return await call.cache.coalesce(call.plan, lookup, fetch)
    return await call.cache.fetch(call.plan, lookup, fetch)


@contextmanager
def gateway_errors(scope: Scope, pool: BackendPool) -> Iterator[None]:
    """Turn a failed exchange into the gateway's documented reply and log category."""
    try:
        yield
    except UpstreamUnavailable:
        classify(scope, unavailable_category(pool))
        raise
    except httpx.PoolTimeout as exc:
        classify(scope, "upstream_pool_busy")
        raise HTTPException(503, "Gateway busy") from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        classify(scope, "upstream_timeout")
        raise HTTPException(504, "Upstream timeout") from exc
    except httpx.HTTPError as exc:
        classify(scope, "upstream_transport")
        raise HTTPException(502, "Upstream unavailable") from exc


def mark_cache_status(scope: Scope, response: Response, looked_up: bool) -> None:
    """Label the reply of a cached service, in its header and its log record."""
    if response.headers.get(STATUS_HEADER) != "HIT":
        response.headers[STATUS_HEADER] = "MISS" if looked_up else "BYPASS"
    observation = context(scope)
    if observation is not None:
        observation.cache_status = response.headers[STATUS_HEADER].lower()


async def forward(request: Request, pool: BackendPool, path: str, *,
                  service: str, cache: ResponseCache) -> Response:
    """Serve from the cache where allowed, otherwise from an upstream instance."""
    if not is_safe_relative_path(path):
        raise HTTPException(400, "Invalid upstream path")

    cached_service = cache.enabled(service)
    consulted = Consulted(request_headers(request))
    if cached_service:
        consulted = await consult_cache(request, cache, service, path, consulted.headers)
        # A fresh entry is served even when no instance is reachable.
        if consulted.lookup is not None and consulted.lookup.entry is not None:
            return cache.respond(consulted.lookup.entry)

    if not pool.has_available_backend():
        classify(request.scope, unavailable_category(pool))
        raise UpstreamUnavailable(pool)
    content = consulted.content
    if content is None:
        content = await read_body(request)

    # Set for writes until we learn the upstream cannot have applied them.
    may_have_written = cached_service and request.method not in SAFE_METHODS
    try:
        with gateway_errors(request.scope, pool):
            try:
                # One budget for waiting on another request, the attempt and any failover.
                async with asyncio.timeout(UPSTREAM_DEADLINE) as deadline:
                    call = Forwarding(request, service, path, consulted.headers, content, cache,
                                      consulted.plan if consulted.lookup is not None else None, deadline)
                    response = await ask_upstream(call, pool, consulted.lookup)
            except NOT_SENT:
                may_have_written = False
                raise
    finally:
        # Before replying, so the writer reads its own write on the next request.
        if may_have_written:
            await cache.invalidate(service)

    if cached_service:
        mark_cache_status(request.scope, response, consulted.lookup is not None)
    if response.status_code >= 500:
        classify(request.scope, "upstream_status")
    return response
