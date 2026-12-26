"""GateForge's initial HTTP reverse proxy."""
import json
import os
import re
from contextlib import asynccontextmanager
from urllib.parse import quote, urlsplit

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

HOP_HEADERS = {
    b"connection", b"keep-alive", b"proxy-authenticate", b"proxy-authorization",
    b"te", b"trailer", b"transfer-encoding", b"upgrade", b"host",
    b"content-length", b"proxy-connection",
}
METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]
MAX_BODY = 2 * 1024 * 1024
MAX_RESPONSE = 4 * 1024 * 1024


def filtered(headers):
    """Strip hop-by-hop and connection-nominated headers."""
    blocked = HOP_HEADERS | {
        name.strip().lower()
        for key, value in headers if key.lower() == b"connection"
        for name in value.split(b",")
    }
    return [(key, value) for key, value in headers if key.lower() not in blocked]


def validate_routes(routes):
    if not isinstance(routes, dict):
        raise ValueError("GATEFORGE_UPSTREAMS must be a JSON object")
    for name, base in routes.items():
        if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", name):
            raise ValueError("Invalid service name")
        if not isinstance(base, str):
            raise ValueError("Upstream must be a URL")
        url = urlsplit(base)
        if (url.scheme not in {"http", "https"} or not url.hostname
                or url.username or url.password or url.query or url.fragment):
            raise ValueError("Upstream must be an HTTP(S) base URL without credentials, query or fragment")
    return routes.copy()


def create_app(routes=None, transport=None):
    if routes is None:
        routes = json.loads(os.getenv("GATEFORGE_UPSTREAMS", '{"demo":"http://127.0.0.1:8001"}'))
    routes = validate_routes(routes)

    @asynccontextmanager
    async def lifespan(app):
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(10, connect=3),
            follow_redirects=False, trust_env=False, transport=transport,
        ) as client:
            app.state.client = client
            yield

    app = FastAPI(title="GateForge", version="0.1.0", lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {"status": "ok", "version": "0.1.0"}

    @app.api_route("/proxy/{service}/{path:path}", methods=["GET"])
    async def proxy(request: Request, service: str, path: str):
        return await forward(request, service, path)

    async def forward(request, service, path):
        if service not in routes:
            raise HTTPException(404, "Unknown service")
        # A caller cannot supply a host, and cannot escape a configured base path.
        if any(part in {".", ".."} for part in path.split("/")) or "\\" in path or "%" in path:
            raise HTTPException(400, "Invalid upstream path")
        target = routes[service].rstrip("/") + "/" + quote(path, safe="/")
        query = request.scope.get("query_string", b"")
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > MAX_BODY:
                raise HTTPException(413, "Request too large")
        headers = [(k, v) for k, v in filtered(request.headers.raw)
                   if not k.lower().startswith(b"x-forwarded-") and k.lower() not in {b"forwarded", b"accept-encoding"}]
        headers.append((b"accept-encoding", b"identity"))
        try:
            url = httpx.URL(target).copy_with(query=query)
            async with request.app.state.client.stream(
                request.method, url, headers=headers, content=bytes(body)
            ) as upstream:
                data = bytearray()
                async for chunk in upstream.aiter_raw():
                    data.extend(chunk)
                    if len(data) > MAX_RESPONSE:
                        raise HTTPException(502, "Upstream response too large")
                response = Response(bytes(data), status_code=upstream.status_code)
                response.raw_headers.extend(filtered(upstream.headers.raw))
                return response
        except httpx.TimeoutException as exc:
            raise HTTPException(504, "Upstream timeout") from exc
        except httpx.HTTPError as exc:
            raise HTTPException(502, "Upstream unavailable") from exc

    # Distinct operations avoid duplicate OpenAPI operation IDs.
    for method in METHODS[1:]:
        app.add_api_route("/proxy/{service}/{path:path}", proxy, methods=[method],
                          name=f"proxy_{method.lower()}")
    return app


app = create_app()
