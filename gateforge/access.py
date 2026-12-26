"""Decide whether a proxy request may proceed before any of its body is read."""

from fastapi import HTTPException
from fastapi.routing import APIRoute
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import Message, Receive, Scope, Send

from gateforge.auth import KEY_HEADER
from gateforge.metrics import METHODS
from gateforge.observability import classify, context, metric
from gateforge.ratelimit import Decision, StoreUnavailable
from gateforge.state import GatewayState


def with_rate_limit_headers(send: Send, decision: Decision) -> Send:
    async def wrapped(message: Message) -> None:
        if message["type"] == "http.response.start":
            message = {**message, "headers": list(message.get("headers", []))}
            headers = MutableHeaders(raw=message["headers"])
            # Replaces any same-named upstream fields so callers see one unambiguous policy.
            for name, value in decision.headers().items():
                headers[name] = value
        await send(message)

    return wrapped


class ProxyRoute(APIRoute):
    """Method, authentication, authorization, admission and quota checks, in that order.

    Authentication runs before admission so anonymous traffic cannot occupy proxy slots.
    The quota is charged after admission so a ``503`` busy reply does not cost a token.
    """

    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["method"] not in METHODS:
            raise HTTPException(405, "Method Not Allowed", headers={"Allow": ", ".join(METHODS)})

        state: GatewayState = scope["app"].state
        principal = state.authenticator.authenticate(Headers(scope=scope).getlist(KEY_HEADER))
        if principal is None:
            metric(scope, "auth_failures_total", "proxy", "invalid_key")
            classify(scope, "authentication")
            # One response for every cause, so it does not reveal the state of a key.
            raise HTTPException(401, "Invalid or missing API key",
                                headers={"WWW-Authenticate": "ApiKey"})
        service = scope["path_params"]["service"]
        # Checked before existence so restricted keys cannot enumerate service names.
        if not principal.allows(service):
            metric(scope, "auth_failures_total", "proxy", "forbidden")
            classify(scope, "authorization")
            raise HTTPException(403, "Access to this service is not permitted")
        if service not in state.upstreams:
            raise HTTPException(404, "Unknown service")
        observation = context(scope)
        if observation is not None:
            observation.service = service

        slots = state.proxy_slots
        if slots.locked():
            classify(scope, "admission_busy")
            raise HTTPException(503, "Gateway busy")
        # An available semaphore acquires without yielding. Hold it through response sending.
        async with slots:
            try:
                decision = await state.limiter.check(principal.client, service)
            except StoreUnavailable as exc:
                metric(scope, "rate_limit_requests_total", service, "unavailable")
                classify(scope, "rate_limiter_unavailable")
                # Fail closed: an unmetered request is never forwarded.
                raise HTTPException(503, "Rate limiter unavailable",
                                    headers={"Retry-After": "1"}) from exc
            if not decision.allowed:
                metric(scope, "rate_limit_requests_total", service, "rejected")
                classify(scope, "rate_limited")
                raise HTTPException(429, "Rate limit exceeded", headers=decision.headers())
            metric(scope, "rate_limit_requests_total", service, "allowed")
            # Cache entries in client scope are partitioned by this identity.
            scope.setdefault("state", {})["client"] = principal.client
            await super().handle(scope, receive, with_rate_limit_headers(send, decision))
