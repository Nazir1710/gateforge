"""Versioned read-only administrative snapshots of this worker."""

import asyncio
import time
from dataclasses import asdict
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel

from gateforge import __version__
from gateforge.admin import require_admin, require_metrics
from gateforge.balancing import StrategyName
from gateforge.cache import CacheStats
from gateforge.circuit import CircuitState
from gateforge.state import GatewayState


class WorkerSnapshot(BaseModel):
    schema_version: Literal[1] = 1
    scope: Literal["worker"] = "worker"


ReadyReason = Literal["ready", "starting", "no_services", "no_proxy_keys", "no_routable_service",
                      "rate_limiter_unavailable"]


class Health(WorkerSnapshot):
    live: bool
    ready: bool
    reason: ReadyReason
    version: str
    uptime_seconds: float


class Traffic(BaseModel):
    completed: int
    errors: int
    status_classes: dict[str, int]


class Quotas(BaseModel):
    allowed: int
    rejected: int
    unavailable: int


class Cache(BaseModel):
    hits: int
    misses: int
    bypasses: int
    stores: int
    coalesced: int
    errors: int


class BackendSnapshot(BaseModel):
    id: str
    healthy: bool
    routable: bool
    circuit: CircuitState
    active_requests: int
    request_attempts: int
    request_failures: int


class ServiceSnapshot(WorkerSnapshot):
    service: str
    strategy: StrategyName
    requests: Traffic
    rate_limit: Quotas
    cache: Cache | None
    upstreams: list[BackendSnapshot]


class Services(WorkerSnapshot):
    services: list[ServiceSnapshot]


class Overview(Health):
    service_count: int
    routable_service_count: int
    upstream_count: int
    healthy_upstream_count: int
    active_requests: int
    incoming_requests: int
    requests: Traffic
    rate_limit: Quotas
    cache: Cache


def private_snapshot(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/admin/analytics", tags=["analytics"],
                   dependencies=[Depends(require_admin), Depends(private_snapshot)])
metrics_router = APIRouter(tags=["metrics"])


async def health_snapshot(state: GatewayState) -> Health:
    started_at = state.started_at
    live = started_at is not None
    ready_reason: ReadyReason = "ready"
    if not live:
        ready_reason = "starting"
    elif not state.upstreams:
        ready_reason = "no_services"
    elif not state.authenticator.has_proxy_key(state.upstreams):
        ready_reason = "no_proxy_keys"
    elif not state.authenticator.has_proxy_key(
        name for name, pool in state.backend_pools.items() if pool.has_ready_backend()
    ):
        ready_reason = "no_routable_service"
    else:
        ping = getattr(state.rate_store, "ready", None)
        if ping is not None:
            try:
                async with asyncio.timeout(0.6):
                    reachable = await ping()
            except Exception:
                reachable = False
            if not reachable:
                ready_reason = "rate_limiter_unavailable"
    return Health(live=live, ready=ready_reason == "ready", reason=ready_reason, version=__version__,
                  uptime_seconds=0 if started_at is None else round(max(0, time.monotonic() - started_at), 3))


@router.get("/health", response_model=Health, responses={503: {"model": Health}})
async def health(request: Request, response: Response):
    snapshot = await health_snapshot(request.app.state)
    if not snapshot.ready:
        response.status_code = 503
    return snapshot


@router.get("/overview", response_model=Overview)
async def overview(request: Request):
    state: GatewayState = request.app.state
    health = await health_snapshot(state)
    pools = state.backend_pools
    all_backends = [item for pool in pools.values() for item in pool.backends]
    caches = state.cache.stats.values()
    return Overview(**dict(health), service_count=len(pools),
                    routable_service_count=sum(pool.has_available_backend() for pool in pools.values()),
                    upstream_count=len(all_backends), healthy_upstream_count=sum(item.healthy for item in all_backends),
                    active_requests=state.metrics.active, incoming_requests=state.metrics.started,
                    requests=Traffic(**state.metrics.request_snapshot()),
                    rate_limit=Quotas(**state.metrics.rate_snapshot()),
                    cache=Cache(**{field: sum(getattr(stats, field) for stats in caches)
                                   for field in asdict(CacheStats())}))


def service_snapshot(state: GatewayState, service: str) -> ServiceSnapshot:
    config = state.upstreams[service]
    cache = state.cache.stats.get(service)
    failures = state.metrics.events["upstream_requests_total"]
    return ServiceSnapshot(service=service, strategy=config.strategy, requests=Traffic(**state.metrics.request_snapshot(service)),
                           rate_limit=Quotas(**state.metrics.rate_snapshot(service)),
                           cache=None if cache is None else Cache(**asdict(cache)),
                           upstreams=[BackendSnapshot(
                               id=backend.identifier, healthy=backend.healthy,
                               routable=backend.healthy and backend.breaker.available(), circuit=backend.circuit_state,
                               active_requests=backend.active_requests, request_attempts=backend.request_attempts,
                               request_failures=failures[service, backend.identifier, "failure"],
                           ) for backend in state.backend_pools[service].backends])


@router.get("/services", response_model=Services)
async def services(request: Request):
    state: GatewayState = request.app.state
    return Services(services=[service_snapshot(state, name) for name in sorted(state.backend_pools)])


@router.get("/services/{service}", response_model=ServiceSnapshot)
async def service(request: Request, service: str):
    state: GatewayState = request.app.state
    if service not in state.backend_pools:
        raise HTTPException(404, "Unknown service")
    return service_snapshot(state, service)


@metrics_router.get("/metrics", dependencies=[Depends(require_metrics)], response_class=Response)
async def metrics(request: Request):
    state: GatewayState = request.app.state
    try:
        content = state.metrics.render(state.backend_pools, state.cache.stats)
    except Exception:
        raise HTTPException(503, "Metrics unavailable") from None
    return Response(content, media_type="text/plain; version=0.0.4; charset=utf-8", headers={"Cache-Control": "no-store"})
