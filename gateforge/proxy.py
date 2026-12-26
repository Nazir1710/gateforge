"""Bounded HTTP forwarding between the ASGI server and configured upstreams."""

import asyncio
from http.cookiejar import CookieJar, DefaultCookiePolicy
from urllib.parse import quote

import httpx
from fastapi import HTTPException, Request, Response
from fastapi.routing import APIRoute
from starlette.requests import ClientDisconnect
from starlette.types import Receive, Scope, Send

from gateforge.config import is_safe_relative_path

METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS")
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 4 * 1024 * 1024
MAX_IN_FLIGHT = 16
BODY_DEADLINE = 10
UPSTREAM_DEADLINE = 15

HOP_HEADERS = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade", b"proxy-connection",
}
CLIENT_HEADERS_TO_REPLACE = {
    b"accept-encoding", b"content-length", b"expect", b"forwarded", b"host",
    b"x-real-ip", b"x-original-url", b"x-original-uri", b"x-rewrite-url",
}


class ProxyRoute(APIRoute):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] not in METHODS:
            raise HTTPException(405, "Method Not Allowed", headers={"Allow": ", ".join(METHODS)})

        slots = scope["app"].state.proxy_slots
        if slots.locked():
            raise HTTPException(503, "Gateway busy")
        # An available semaphore acquires without yielding. Hold it through response sending.
        async with slots:
            await super().handle(scope, receive, send)


def create_client(transport: httpx.AsyncBaseTransport | None = None) -> httpx.AsyncClient:
    client = httpx.AsyncClient(
        # Forward each caller's Cookie and upstream Set-Cookie without retaining session state.
        cookies=CookieJar(policy=DefaultCookiePolicy(allowed_domains=())),
        timeout=httpx.Timeout(10, connect=3, pool=2),
        limits=httpx.Limits(max_connections=MAX_IN_FLIGHT, max_keepalive_connections=MAX_IN_FLIGHT),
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
    headers = [(key, value) for key, value in headers if key not in {b"content-length", b"host"}]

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


async def forward(request: Request, base: httpx.URL | None, path: str) -> Response:
    if base is None:
        raise HTTPException(404, "Unknown service")
    if not is_safe_relative_path(path):
        raise HTTPException(400, "Invalid upstream path")

    try:
        url = base.copy_with(
            path=base.raw_path.decode("ascii").rstrip("/") + "/" + quote(path, safe="/"),
            query=request.scope["query_string"] or None,
        )
    except (httpx.InvalidURL, UnicodeError) as exc:
        raise HTTPException(400, "Invalid upstream path or query") from exc

    content = await read_body(request)
    try:
        async with asyncio.timeout(UPSTREAM_DEADLINE):
            async with request.app.state.client.stream(
                request.method, url, headers=request_headers(request), content=content,
            ) as upstream:
                return await relay_response(request.method, upstream)
    except httpx.PoolTimeout as exc:
        raise HTTPException(503, "Gateway busy") from exc
    except (TimeoutError, httpx.TimeoutException) as exc:
        raise HTTPException(504, "Upstream timeout") from exc
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Upstream unavailable") from exc
