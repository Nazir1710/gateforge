"""Cache statistics and invalidation, for keys explicitly marked as administrators."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response, Security
from fastapi.security import APIKeyHeader

from gateforge.auth import KEY_HEADER, Principal
from gateforge.observability import classify, metric

# The checks read the raw headers themselves. This declares the header in OpenAPI and /docs.
api_key_scheme = APIKeyHeader(name=KEY_HEADER, auto_error=False)


def authenticate(request: Request, surface: str) -> Principal:
    principal = request.app.state.authenticator.authenticate(request.headers.getlist(KEY_HEADER))
    if principal is None:
        metric(request.scope, "auth_failures_total", surface, "invalid_key")
        classify(request.scope, "authentication")
        raise HTTPException(401, "Invalid or missing API key", headers={"WWW-Authenticate": "ApiKey"})
    return principal


def require_admin(request: Request,
                  _: str | None = Security(api_key_scheme)) -> None:
    principal = authenticate(request, "admin")
    # Access to every service ("*") does not imply this.
    if not principal.admin:
        metric(request.scope, "auth_failures_total", "admin", "forbidden")
        classify(request.scope, "authorization")
        raise HTTPException(403, "Administrator access is required")


def require_metrics(request: Request,
                    _: str | None = Security(api_key_scheme)) -> None:
    principal = authenticate(request, "metrics")
    if not (principal.admin or principal.metrics):
        metric(request.scope, "auth_failures_total", "metrics", "forbidden")
        classify(request.scope, "authorization")
        raise HTTPException(403, "Metrics access is required")


router = APIRouter(prefix="/admin/cache", dependencies=[Depends(require_admin)], responses={
    401: {"description": "Missing, invalid, expired or revoked API key"},
    403: {"description": "The key is not an administrator"},
})


@router.get("")
async def statistics(request: Request):
    """Counters since this worker started. They are not shared between workers."""
    return {"services": {name: vars(stats) for name, stats in request.app.state.cache.stats.items()}}


@router.delete("/{service}", status_code=204)
async def invalidate(request: Request, service: str):
    cache = request.app.state.cache
    if not cache.enabled(service):
        raise HTTPException(404, "Service has no cache")
    if not await cache.invalidate(service):
        raise HTTPException(503, "Cache unavailable; invalidation is pending on this worker")
    return Response(status_code=204)
