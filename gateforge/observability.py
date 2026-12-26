"""Safe request context, correlated JSON logging and best-effort instrumentation."""

import asyncio
import json
import logging
import os
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateforge.metrics import METHODS

REQUEST_ID = b"x-request-id"
UUID_HEADER = re.compile(rb"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
current_request_id: ContextVar[str | None] = ContextVar("gateforge_request_id", default=None)
LOG_LEVELS = {"DEBUG": logging.DEBUG, "INFO": logging.INFO, "WARNING": logging.WARNING,
              "ERROR": logging.ERROR, "OFF": logging.CRITICAL + 1}
logger = logging.getLogger("gateforge.events")
if not logger.handlers:
    logger.addHandler(logging.StreamHandler())
logger.setLevel(logging.DEBUG)
logger.propagate = False


def log_level() -> int:
    name = os.getenv("GATEFORGE_LOG_LEVEL", "INFO").upper()
    if name not in LOG_LEVELS:
        raise ValueError("GATEFORGE_LOG_LEVEL must be DEBUG, INFO, WARNING, ERROR or OFF")
    return LOG_LEVELS[name]


def safely(operation, *args):
    try:
        return operation(*args)
    except Exception:
        # A telemetry backend or logging handler must never change a gateway decision.
        return None


@dataclass
class RequestContext:
    request_id: str
    method: str
    service: str = ""
    upstream: str | None = None
    cache_status: str | None = None
    retries: int = 0
    error_category: str | None = None


def context(scope: Scope) -> RequestContext | None:
    return scope.get("state", {}).get("observation")


def metric(scope: Scope, name: str, *labels: str) -> None:
    safely(scope["app"].state.metrics.event, name, *labels)


def classify(scope: Scope, category: str) -> None:
    observation = context(scope)
    if observation is not None:
        observation.error_category = category


def emit(level: int, threshold: int, event: str, **fields) -> None:
    if level >= threshold:
        timestamp = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        logger.log(level, json.dumps({"timestamp": timestamp, "level": logging.getLevelName(level),
                                      "event": event, **fields}, separators=(",", ":")))


def circuit_transition(metrics, threshold: int, service: str, upstream: str, previous: str, current: str) -> None:
    safely(metrics.event, "circuit_transitions_total", service, upstream, previous, current)
    safely(emit_circuit, threshold, service, upstream, previous, current)


def emit_circuit(threshold: int, service: str, upstream: str, previous: str, current: str) -> None:
    emit(logging.WARNING if current == "open" else logging.INFO, threshold, "circuit_transition",
         request_id=current_request_id.get(), service=service, upstream=upstream, previous_state=previous, state=current)


class ObserveRequests:
    def __init__(self, app: ASGIApp, state, threshold: int):
        self.app, self.state, self.threshold = app, state, threshold

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        ids = [value for key, value in scope["headers"] if key.lower() == REQUEST_ID]
        request_id = ids[0].decode("ascii") if len(ids) == 1 and UUID_HEADER.fullmatch(ids[0]) else str(uuid4())
        method = scope["method"] if scope["method"] in METHODS else "OTHER"
        observation = RequestContext(request_id, method)
        scope.setdefault("state", {})["observation"] = observation
        token = current_request_id.set(request_id)
        metrics = self.state.metrics
        counted = safely(metrics.start_request)
        started = time.perf_counter()
        status = 500

        async def correlate(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = {**message, "headers": list(message.get("headers", []))}
                MutableHeaders(raw=message["headers"])["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, correlate)
        except asyncio.CancelledError:
            status = 499
            observation.error_category = "cancelled"
            raise
        except Exception:
            observation.error_category = "internal_error"
            raise
        finally:
            elapsed = max(0, time.perf_counter() - started)
            if counted:
                safely(metrics.finish_request, observation.service, method, status, elapsed)
            safely(self._log_request, observation, status, elapsed)
            current_request_id.reset(token)

    def _log_request(self, observation: RequestContext, status: int, elapsed: float) -> None:
        category = observation.error_category
        if category is None and status >= 400:
            category = "server_error" if status >= 500 else "client_error"
        emit(logging.ERROR if category == "internal_error" else logging.WARNING if status >= 500 else logging.INFO,
             self.threshold, "request_completed", request_id=observation.request_id, method=observation.method,
             service=observation.service or None, upstream=observation.upstream, status=status,
             duration_ms=round(elapsed * 1000, 3), cache_status=observation.cache_status,
             retries=observation.retries, error_category=category)
