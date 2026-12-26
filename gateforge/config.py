"""Load and validate trusted configuration before serving requests."""

import json
import os
import re
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast
from urllib.parse import quote, unquote, urlsplit

import httpx

from gateforge.auth import ALL_SERVICES, KeyRecord
from gateforge.balancing import STRATEGIES, HealthConfig, InstanceConfig, ServiceConfig, StrategyName
from gateforge.cache_policy import SCOPES, TOKEN, CacheConfig
from gateforge.circuit import CircuitConfig
from gateforge.memory_cache import DEFAULT_MAX_BYTES
from gateforge.ratelimit import RateLimit

DEFAULT_UPSTREAMS = '{"demo":"http://127.0.0.1:8001"}'
DEFAULT_RATE_LIMIT = RateLimit(capacity=20, refill_rate=10)
MAX_CAPACITY = 1_000_000
MAX_REFILL_RATE = 1_000_000
MAX_REFILL_SECONDS = 86_400
SERVICE_NAME = re.compile(r"[a-zA-Z0-9_-]+")
CLIENT_NAME = re.compile(r"[a-zA-Z0-9_.-]{1,64}")
KEY_ID = re.compile(r"[0-9a-f]{16}")
KEY_HASH = re.compile(r"sha256:([0-9a-f]{64})")
REQUIRED_KEY_FIELDS = {"id", "client", "hash", "services"}
KEY_FIELDS = REQUIRED_KEY_FIELDS | {"expires_at", "revoked", "admin", "metrics"}
MAX_CACHE_TTL = 86_400
MAX_CACHE_ENTRY = 4 * 1024 * 1024
MAX_CACHE_BYTES = 1024 * 1024 * 1024
AMBIGUOUS_PATH = re.compile(r"[\\%;\x00-\x1f\x7f]")
HOST_NAME = re.compile(rb"[a-zA-Z0-9._-]+")


def is_safe_relative_path(path: str) -> bool:
    return (
        not path.startswith("/")
        and not AMBIGUOUS_PATH.search(path)
        and not any(segment in {".", ".."} for segment in path.split("/"))
    )


def parse_upstream(base: str) -> httpx.URL:
    error = "Upstream must be an HTTP(S) base URL with a valid host, port and path"
    if not isinstance(base, str) or any(
        char.isspace() or char in "?#\\" or ord(char) < 32 or ord(char) == 127 for char in base
    ):
        raise ValueError(error)

    try:
        parts = urlsplit(base)
        port = parts.port
        path = unquote(parts.path, errors="strict").removeprefix("/")
        url = httpx.URL(base)
    except (ValueError, httpx.InvalidURL):
        raise ValueError(error) from None

    if (
        url.scheme not in {"http", "https"}
        or not parts.hostname
        or not url.host
        or "@" in parts.netloc
        or "%" in parts.netloc
        or parts.netloc.endswith(":")
        or port == 0
        or (":" not in url.host and not HOST_NAME.fullmatch(url.raw_host))
        or "%2f" in parts.path.lower()
        or not is_safe_relative_path(path)
    ):
        raise ValueError(error)
    return url


def upstream_url(base: httpx.URL, suffix: str, query: bytes = b"") -> httpx.URL:
    return base.copy_with(path=base.raw_path.decode("ascii").rstrip("/") + "/" + quote(suffix, safe="/"),
                          query=query or None)


def parse_health_check(raw: object) -> HealthConfig | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"path", "interval", "timeout", "failure_threshold", "recovery_threshold", "jitter"}:
        raise ValueError("Invalid health_check fields")
    config = HealthConfig(**raw)
    if (not isinstance(config.path, str) or not config.path.startswith("/")
            or any(char in config.path for char in "?#") or not is_safe_relative_path(config.path[1:])):
        raise ValueError("health_check path must be a safe path starting with '/'")
    for name in ("interval", "timeout"):
        value = getattr(config, name)
        if type(value) not in (int, float) or not 0.1 <= value <= 3600:
            raise ValueError(f"health_check {name} must be 0.1 to 3600 seconds")
    for name in ("failure_threshold", "recovery_threshold"):
        value = getattr(config, name)
        if type(value) is not int or not 1 <= value <= 100:
            raise ValueError(f"health_check {name} must be an integer from 1 to 100")
    if type(config.jitter) not in (int, float) or not 0 <= config.jitter <= 0.5:
        raise ValueError("health_check jitter must be a fraction from 0 to 0.5")
    return config


def parse_circuit_breaker(raw: object) -> CircuitConfig | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"failure_threshold", "recovery_timeout", "half_open_max_requests", "failure_statuses"}:
        raise ValueError("Invalid circuit_breaker fields")
    if "failure_statuses" in raw:
        statuses = raw["failure_statuses"]
        if not isinstance(statuses, list) or not all(type(status) is int and 500 <= status <= 599 for status in statuses):
            raise ValueError("circuit_breaker failure_statuses must be a list of HTTP 5xx statuses")
        raw = {**raw, "failure_statuses": frozenset(statuses)}
    config = CircuitConfig(**raw)
    if type(config.failure_threshold) is not int or not 1 <= config.failure_threshold <= 100:
        raise ValueError("circuit_breaker failure_threshold must be an integer from 1 to 100")
    if type(config.recovery_timeout) not in (int, float) or not 0.1 <= config.recovery_timeout <= 3600:
        raise ValueError("circuit_breaker recovery_timeout must be 0.1 to 3600 seconds")
    if type(config.half_open_max_requests) is not int or not 1 <= config.half_open_max_requests <= 16:
        raise ValueError("circuit_breaker half_open_max_requests must be an integer from 1 to 16")
    return config


def parse_cache(raw: object) -> CacheConfig | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or "ttl" not in raw or set(raw) - {"ttl", "scope", "max_entry_bytes", "credential_headers"}:
        raise ValueError("cache needs ttl and allows only scope, max_entry_bytes and credential_headers besides")
    names = raw.get("credential_headers", [])
    if not isinstance(names, list) or not all(
        isinstance(name, str) and name.isascii() and len(name) <= 128 and TOKEN.fullmatch(name.lower())
        and name.lower() != "x-api-key" for name in names
    ):
        raise ValueError("cache credential_headers must list upstream HTTP field names other than X-API-Key")
    config = CacheConfig(**{**raw, "credential_headers": frozenset(name.lower().encode("ascii") for name in names)})
    if type(config.ttl) not in (int, float) or not 0.1 <= config.ttl <= MAX_CACHE_TTL:
        raise ValueError(f"cache ttl must be 0.1 to {MAX_CACHE_TTL} seconds")
    if config.scope not in SCOPES:
        raise ValueError("cache scope must be 'client' or 'shared'")
    if type(config.max_entry_bytes) is not int or not 1 <= config.max_entry_bytes <= MAX_CACHE_ENTRY:
        raise ValueError(f"cache max_entry_bytes must be an integer from 1 to {MAX_CACHE_ENTRY}")
    return config


def parse_service(raw: object) -> ServiceConfig:
    if isinstance(raw, str):
        return ServiceConfig((InstanceConfig(parse_upstream(raw)),))
    if not isinstance(raw, dict) or set(raw) - {"instances", "strategy", "health_check", "circuit_breaker", "cache"}:
        raise ValueError("Expected an upstream URL or service settings with instances, strategy, "
                         "health_check, circuit_breaker and cache")
    strategy = raw.get("strategy", "round_robin")
    if not isinstance(strategy, str) or strategy not in STRATEGIES:
        raise ValueError("Unknown strategy. Choose round_robin, weighted_round_robin or least_active")
    entries = raw.get("instances")
    if not isinstance(entries, list) or not entries:
        raise ValueError("instances must be a non-empty list")
    health = parse_health_check(raw.get("health_check", {}))
    instances = []
    destinations = set()
    for entry in entries:
        if isinstance(entry, str):
            entry = {"url": entry}
        if not isinstance(entry, dict) or "url" not in entry or set(entry) - {"url", "weight"}:
            raise ValueError("An instance must provide a URL and can set a weight")
        weight = entry.get("weight", 1)
        if type(weight) is not int or not 1 <= weight <= 1000:
            raise ValueError("Instance weight must be an integer from 1 to 1000")
        base = parse_upstream(entry["url"])
        try:
            normalized = upstream_url(base, "")
            if health is not None:
                upstream_url(base, health.path[1:])
        except (httpx.InvalidURL, UnicodeError):
            raise ValueError("Invalid health check or upstream path") from None
        if normalized in destinations:
            raise ValueError("Duplicate instance URL")
        destinations.add(normalized)
        instances.append(InstanceConfig(base, weight))
    return ServiceConfig(tuple(instances), cast(StrategyName, strategy), health,
                         parse_circuit_breaker(raw.get("circuit_breaker", {})), parse_cache(raw.get("cache")))


def load_routes(routes: dict[str, object] | None = None) -> dict[str, ServiceConfig]:
    if routes is None:
        try:
            routes = parse_json("GATEFORGE_UPSTREAMS", os.getenv("GATEFORGE_UPSTREAMS", DEFAULT_UPSTREAMS))
        except ValueError:
            raise ValueError("GATEFORGE_UPSTREAMS must be a JSON object without duplicate fields") from None
    if not isinstance(routes, dict):
        raise ValueError("GATEFORGE_UPSTREAMS must be a JSON object")

    upstreams = {}
    for name, service in routes.items():
        if not isinstance(name, str) or not SERVICE_NAME.fullmatch(name):
            raise ValueError("Invalid service name")
        try:
            upstreams[name] = parse_service(service)
        except ValueError as exc:
            raise ValueError(f"Invalid configuration for service {name!r}. {exc}") from None
    return upstreams


def reject_duplicate_fields(pairs: list[tuple[str, object]]) -> dict:
    # JSON keeps the last duplicate, which could silently undo "revoked": true.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate field")
    return result


def parse_json(name: str, value: str) -> object:
    try:
        return json.loads(value, object_pairs_hook=reject_duplicate_fields)
    except (ValueError, RecursionError):
        # The parser's message could quote the input, so it is not included.
        raise ValueError(f"{name} must be valid JSON without duplicate fields") from None


def parse_expiry(value: object) -> float:
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        if parsed.tzinfo is not None:
            return parsed.timestamp()
    raise ValueError


def parse_key_record(record: object) -> KeyRecord:
    """Validate one hashed key record. Errors name the field and never echo its value."""
    if not isinstance(record, dict):
        raise ValueError("must be an object")
    # A misspelled field such as "revokd" must not be silently ignored.
    if set(record) - KEY_FIELDS or REQUIRED_KEY_FIELDS - set(record):
        raise ValueError(
            "needs id, client, hash and services, and allows only expires_at, revoked, admin and metrics besides"
        )

    key_id, client, key_hash, services = (record[name] for name in ("id", "client", "hash", "services"))
    if not isinstance(key_id, str) or not KEY_ID.fullmatch(key_id):
        raise ValueError("has an invalid id (16 lowercase hex characters)")
    if not isinstance(client, str) or not CLIENT_NAME.fullmatch(client):
        raise ValueError("has an invalid client (1-64 letters, digits, '_', '.' or '-')")
    matched = KEY_HASH.fullmatch(key_hash) if isinstance(key_hash, str) else None
    if matched is None:
        raise ValueError("has an invalid hash (sha256:<64 hex characters>)")
    if not isinstance(services, list) or not all(
        isinstance(name, str) and (name == ALL_SERVICES or SERVICE_NAME.fullmatch(name))
        for name in services
    ):
        raise ValueError("has invalid services (a list of service names or '*')")

    expires_at = None
    if "expires_at" in record:
        try:
            expires_at = parse_expiry(record["expires_at"])
        except (ValueError, OverflowError):
            raise ValueError("has an invalid expires_at (ISO 8601 with a time zone)") from None
    revoked = record.get("revoked", False)
    if not isinstance(revoked, bool):
        raise ValueError("has an invalid revoked flag (true or false)")

    admin = record.get("admin", False)
    if not isinstance(admin, bool):
        raise ValueError("has an invalid admin flag (true or false)")
    metrics = record.get("metrics", False)
    if not isinstance(metrics, bool):
        raise ValueError("has an invalid metrics flag (true or false)")

    return KeyRecord(key_id, client, bytes.fromhex(matched[1]), frozenset(services),
                     expires_at, revoked, admin, metrics)


def load_api_keys(records: list[dict] | None = None) -> list[KeyRecord]:
    """Read hashed key records. With none configured, every proxy request is rejected."""
    if records is None:
        inline = os.getenv("GATEFORGE_API_KEYS")
        path = os.getenv("GATEFORGE_API_KEYS_FILE")
        if inline and path:
            raise ValueError("Set only one of GATEFORGE_API_KEYS and GATEFORGE_API_KEYS_FILE")
        if path:
            try:
                inline = Path(path).read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                raise ValueError("GATEFORGE_API_KEYS_FILE cannot be read") from None
            records = parse_json("GATEFORGE_API_KEYS_FILE", inline)
        else:
            records = parse_json("GATEFORGE_API_KEYS", inline or "[]")
    if not isinstance(records, list):
        raise ValueError("API keys must be a JSON array of records")

    parsed: dict[str, KeyRecord] = {}
    for index, record in enumerate(records):
        try:
            key = parse_key_record(record)
        except ValueError as exc:
            raise ValueError(f"API key record {index} {exc}") from None
        if key.key_id in parsed:
            raise ValueError(f"API key record {index} repeats an id")
        parsed[key.key_id] = key
    return list(parsed.values())


def make_rate_limit(capacity: object, refill_rate: object) -> RateLimit:
    if type(capacity) is not int or not 1 <= capacity <= MAX_CAPACITY:
        raise ValueError(f"Rate limit capacity must be an integer from 1 to {MAX_CAPACITY}")
    if (
        type(refill_rate) not in (int, float)
        or not 0 < refill_rate <= MAX_REFILL_RATE
        or capacity / refill_rate > MAX_REFILL_SECONDS
    ):
        raise ValueError(
            "Rate limit refill_rate must be positive tokens per second and refill "
            "an empty bucket within a day"
        )
    return RateLimit(capacity, float(refill_rate))


def load_rate_limit() -> RateLimit:
    capacity = os.getenv("GATEFORGE_RATE_LIMIT_CAPACITY", str(DEFAULT_RATE_LIMIT.capacity))
    refill_rate = os.getenv("GATEFORGE_RATE_LIMIT_REFILL_RATE", str(DEFAULT_RATE_LIMIT.refill_rate))
    try:
        return make_rate_limit(int(capacity), float(refill_rate))
    except ValueError as exc:
        raise ValueError(f"Invalid default rate limit. {exc}") from None


def load_service_rate_limits(
    services: Collection[str], limits: dict[str, dict] | None = None,
) -> dict[str, RateLimit]:
    name = "GATEFORGE_SERVICE_RATE_LIMITS"
    if limits is None:
        limits = parse_json(name, os.getenv(name) or "{}")
    if not isinstance(limits, dict):
        raise ValueError(f"{name} must be a JSON object")

    parsed = {}
    for service, limit in limits.items():
        # A typo here would leave a service without its intended limit.
        if service not in services:
            raise ValueError(f"{name} names a service that is not in the upstream configuration")
        if not isinstance(limit, dict) or set(limit) != {"capacity", "refill_rate"}:
            raise ValueError(f"{name} entries need exactly capacity and refill_rate")
        parsed[service] = make_rate_limit(limit["capacity"], limit["refill_rate"])
    return parsed


@dataclass(frozen=True)
class StoreSettings:
    backend: str = "memory"
    redis_url: str | None = field(default=None, repr=False)  # May contain a password.


def load_store_settings() -> StoreSettings:
    backend = os.getenv("GATEFORGE_RATE_LIMIT_BACKEND", "memory")
    if backend == "memory":
        return StoreSettings()
    if backend != "redis":
        raise ValueError("GATEFORGE_RATE_LIMIT_BACKEND must be 'memory' or 'redis'")

    return StoreSettings("redis", load_redis_url("GATEFORGE_REDIS_URL"))


def load_redis_url(name: str) -> str:
    error = f"{name} must be a redis://, rediss:// or unix:// URL"
    url = os.getenv(name, "")
    try:
        parts = urlsplit(url)
        _ = parts.port  # Raises for a malformed port.
    except ValueError:
        raise ValueError(error) from None
    if (
        parts.scheme not in {"redis", "rediss", "unix"}
        or (parts.scheme == "unix" and (parts.netloc or not parts.path.startswith("/")))
        or (parts.scheme != "unix" and (not parts.hostname or parts.port == 0))
        or "#" in url
        or any(char.isspace() or ord(char) < 32 or ord(char) == 127 for char in url)
    ):
        raise ValueError(error)
    return url


@dataclass(frozen=True)
class CacheSettings:
    backend: str = "memory"
    redis_url: str | None = field(default=None, repr=False)
    max_bytes: int = DEFAULT_MAX_BYTES


def load_cache_settings() -> CacheSettings:
    backend = os.getenv("GATEFORGE_CACHE_BACKEND", "memory")
    if backend == "redis":
        return CacheSettings("redis", load_redis_url("GATEFORGE_CACHE_REDIS_URL"))
    if backend != "memory":
        raise ValueError("GATEFORGE_CACHE_BACKEND must be 'memory' or 'redis'")
    value = os.getenv("GATEFORGE_CACHE_MAX_BYTES", str(DEFAULT_MAX_BYTES))
    if not value.isdigit() or not 1 <= int(value) <= MAX_CACHE_BYTES:
        raise ValueError(f"GATEFORGE_CACHE_MAX_BYTES must be from 1 to {MAX_CACHE_BYTES}")
    return CacheSettings(max_bytes=int(value))
