"""FastAPI routes and application lifecycle."""

import asyncio
from contextlib import asynccontextmanager

import httpx
from fastapi import APIRouter, FastAPI, Request

from gateforge import __version__
from gateforge.config import load_routes
from gateforge.proxy import MAX_IN_FLIGHT, METHODS, ProxyRoute, create_client, forward


def create_app(
    routes: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    upstreams = load_routes(routes)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with create_client(transport) as client:
            app.state.client = client
            app.state.proxy_slots = asyncio.Semaphore(MAX_IN_FLIGHT)
            yield

    app = FastAPI(title="GateForge", version=__version__, lifespan=lifespan)

    @app.get("/health")
    async def health():
        return {"status": "ok", "version": __version__}

    async def proxy(request: Request, service: str, path: str):
        return await forward(request, upstreams.get(service), path)

    router = APIRouter(route_class=ProxyRoute)
    for method in METHODS:
        # A separate route gives each method a distinct OpenAPI operation ID.
        name = "proxy" if method == "GET" else f"proxy_{method.lower()}"
        router.add_api_route("/proxy/{service}/{path:path}", proxy, methods=[method], name=name)
    app.include_router(router)
    return app


app = create_app()
