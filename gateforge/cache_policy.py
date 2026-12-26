"""Which requests and responses may be cached, and under what key.

Deliberately a small, conservative subset of RFC 9111: no revalidation, no stale
responses, no ranges. When in doubt, the answer is "do not cache".
"""

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from email.utils import parsedate_to_datetime

Headers = Iterable[tuple[bytes, bytes]]

CLIENT_SCOPE = "client"
SHARED_SCOPE = "shared"
SCOPES = (CLIENT_SCOPE, SHARED_SCOPE)
# Credentials mark a response as personal. Ranges and validators need logic not implemented here.
BYPASS_HEADERS = {
    b"authorization", b"cookie", b"proxy-authorization", b"range", b"if-match", b"if-none-match",
    b"if-modified-since", b"if-unmodified-since", b"if-range", b"transfer-encoding", b"upgrade",
}
# x-api-key belongs to GateForge itself and is stripped before upstream forwarding.
CREDENTIAL_HEADERS = frozenset({
    b"x-authorization", b"x-auth-token", b"x-access-token", b"x-id-token",
    b"x-session-token", b"x-service-token", b"x-client-secret", b"x-amz-security-token",
    b"x-forwarded-authorization",
})
# Instructions to the cache itself. The gateway consumes them on cacheable requests, so
# they are neither forwarded nor part of the key.
CACHE_DIRECTIVE_HEADERS = {b"cache-control", b"pragma"}
TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9a-z-]+")
_TOKEN = r"[!#$%&'*+.^_`|~0-9A-Za-z-]+"
_ARGUMENT = rf'(?:{_TOKEN}|"(?:[^"\\]|\\.)*")'
# A whole Cache-Control field: comma-separated "name" or "name=argument", empty elements allowed.
FIELD = re.compile(rf"[ \t,]*(?:{_TOKEN}(?:[ \t]*=[ \t]*{_ARGUMENT})?[ \t]*(?:,[ \t,]*|$))*")
DIRECTIVE = re.compile(rf"({_TOKEN})(?:[ \t]*=[ \t]*({_ARGUMENT}))?")
SECONDS = re.compile(r"[0-9]{1,10}")


@dataclass(frozen=True)
class CacheConfig:
    ttl: float
    scope: str = CLIENT_SCOPE
    max_entry_bytes: int = 256 * 1024
    credential_headers: frozenset[bytes] = frozenset()


@dataclass(frozen=True)
class RequestPolicy:
    lookup: bool  # May be answered from the cache.
    max_age: int | None = None


def values(headers: Headers, name: bytes) -> list[str]:
    return [value.decode("latin-1") for key, value in headers if key.lower() == name]


def directives(headers: Headers) -> dict[str, list[str]] | None:
    """Parse every Cache-Control field into {directive: [argument, ...]}.

    None if any field is malformed: it might be hiding "no-store" or "private".
    """
    parsed: dict[str, list[str]] = {}
    for field in values(headers, b"cache-control"):
        if not FIELD.fullmatch(field):
            return None
        for name, argument in DIRECTIVE.findall(field):
            parsed.setdefault(name.lower(), []).append(argument.strip('"'))
    return parsed


def seconds(arguments: list[str]) -> int | None:
    """One unambiguous non-negative integer, or None."""
    if len(set(arguments)) != 1 or not SECONDS.fullmatch(arguments[0]):
        return None
    return int(arguments[0])


def request_policy(method: str, headers: Headers, credential_headers: frozenset[bytes] = frozenset()) -> RequestPolicy | None:
    """None means the cache takes no part: nothing is read and nothing is stored."""
    headers = list(headers)
    names = {key.lower() for key, _ in headers}
    if method != "GET" or names & (BYPASS_HEADERS | CREDENTIAL_HEADERS | credential_headers):
        return None
    if any(value.strip() != "0" for value in values(headers, b"content-length")):
        return None
    control = directives(headers)
    if control is None or "no-store" in control:
        return None
    # no-cache, only-if-cached, min-fresh and the rest are answered by asking the upstream.
    lookup = not set(control) - {"max-age"} and not any(
        "no-cache" in value.lower() for value in values(headers, b"pragma"))
    max_age = None
    if "max-age" in control:
        max_age = seconds(control["max-age"])
        lookup = lookup and max_age is not None
    return RequestPolicy(lookup, max_age)


def response_lifetime(status: int, headers: Headers, ttl: float, now: float) -> tuple[float, int] | None:
    """Return (seconds the response may be kept, its Age on arrival), or None to not store it."""
    headers = list(headers)
    names = {key.lower() for key, _ in headers}
    if status != 200 or names & {b"set-cookie", b"content-range"}:
        return None
    control = directives(headers)
    if control is None or set(control) & {"no-store", "private", "no-cache"}:
        return None
    if any("*" in value for value in values(headers, b"vary")):
        return None
    if any(value.strip().lower() != "identity" for value in values(headers, b"content-encoding")):
        return None
    if any("no-cache" in value.lower() for value in values(headers, b"pragma")):
        return None

    age = 0
    if b"age" in names:
        age = seconds([value.strip() for value in values(headers, b"age")])
        if age is None:
            return None

    fresh_for: float | None = None
    for name in ("s-maxage", "max-age"):
        if name in control:
            fresh_for = seconds(control[name])
            if fresh_for is None:
                return None
            break
    else:
        if b"expires" in names:
            try:
                expires, = values(headers, b"expires")
                date = values(headers, b"date")
                sent = parsedate_to_datetime(date[0]).timestamp() if len(date) == 1 else now
                fresh_for = parsedate_to_datetime(expires).timestamp() - sent
            except (ValueError, TypeError, OverflowError):
                return None

    # The operator's TTL caps whatever the upstream allows, and applies when it says nothing.
    lifetime = min(ttl, (ttl if fresh_for is None else fresh_for) - age)
    return (lifetime, age) if lifetime > 0 else None


def cache_key(*, client: str | None, service: str, fingerprint: str, method: str, path: str,
              query: bytes, headers: Headers) -> str:
    """Hash everything that can change what the upstream answers.

    ``headers`` must be everything forwarded to the upstream. Then any request header a
    ``Vary`` could name is already covered. Sorting is stable: repeated fields keep their relative order.
    """
    material = [
        1, client, service, fingerprint, method, path, query.decode("latin-1"),
        [[key.decode("latin-1"), value.decode("latin-1")]
         for key, value in sorted(headers, key=lambda item: item[0])],
    ]
    return hashlib.sha256(json.dumps(material, separators=(",", ":")).encode()).hexdigest()
