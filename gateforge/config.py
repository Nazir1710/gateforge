"""Load and validate trusted upstream configuration before serving requests."""

import json
import os
import re
from urllib.parse import unquote, urlsplit

import httpx

DEFAULT_UPSTREAMS = '{"demo":"http://127.0.0.1:8001"}'
SERVICE_NAME = re.compile(r"[a-zA-Z0-9_-]+")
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


def load_routes(routes: dict[str, str] | None = None) -> dict[str, httpx.URL]:
    if routes is None:
        try:
            routes = json.loads(os.getenv("GATEFORGE_UPSTREAMS", DEFAULT_UPSTREAMS))
        except json.JSONDecodeError:
            raise ValueError("GATEFORGE_UPSTREAMS must be a JSON object") from None
    if not isinstance(routes, dict):
        raise ValueError("GATEFORGE_UPSTREAMS must be a JSON object")

    upstreams = {}
    for name, base in routes.items():
        if not isinstance(name, str) or not SERVICE_NAME.fullmatch(name):
            raise ValueError("Invalid service name")
        try:
            upstreams[name] = parse_upstream(base)
        except ValueError as exc:
            raise ValueError(f"Invalid configuration for service {name!r}. {exc}") from None
    return upstreams
