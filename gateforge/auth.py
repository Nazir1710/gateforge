"""API key generation, hashed records, authentication and service authorization."""

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

KEY_HEADER = "X-API-Key"
# gf_<public key id>_<secret>. 32 random bytes encode to 43 URL-safe characters.
KEY_PATTERN = re.compile(r"gf_([0-9a-f]{16})_[A-Za-z0-9_-]{43}")
ALL_SERVICES = "*"
# Compared against when the key id is unknown, so both paths do the same work.
_UNKNOWN_DIGEST = bytes(32)


@dataclass(frozen=True)
class KeyRecord:
    key_id: str
    client: str
    digest: bytes = field(repr=False)
    services: frozenset[str]
    expires_at: float | None = None
    revoked: bool = False
    admin: bool = False
    metrics: bool = False


@dataclass(frozen=True)
class Principal:
    """The authenticated caller. It carries no secret material."""

    client: str
    key_id: str
    services: frozenset[str]
    admin: bool = False
    metrics: bool = False

    def allows(self, service: str) -> bool:
        return ALL_SERVICES in self.services or service in self.services


def hash_key(api_key: str) -> bytes:
    # A fast hash is enough because keys carry 256 random bits and are never chosen by people.
    return hashlib.sha256(api_key.encode("ascii")).digest()


def generate_key() -> tuple[str, str]:
    """Return a new (key_id, api_key) pair. The key itself is never stored."""
    key_id = secrets.token_hex(8)
    return key_id, f"gf_{key_id}_{secrets.token_urlsafe(32)}"


class Authenticator:
    def __init__(self, records: Iterable[KeyRecord], clock: Callable[[], float] = time.time):
        self._records = {record.key_id: record for record in records}
        self._clock = clock

    def __len__(self) -> int:
        return len(self._records)

    def has_proxy_key(self, services: Iterable[str]) -> bool:
        names = set(services)
        now = self._clock()
        return bool(names) and any(
            not record.revoked and (record.expires_at is None or now < record.expires_at)
            and (ALL_SERVICES in record.services or not record.services.isdisjoint(names))
            for record in self._records.values()
        )

    def authenticate(self, presented: Sequence[str]) -> Principal | None:
        """Accept exactly one well-formed, known, unexpired and unrevoked key."""
        if len(presented) != 1:
            return None
        match = KEY_PATTERN.fullmatch(presented[0])
        if match is None:
            return None

        record = self._records.get(match[1])
        expected = _UNKNOWN_DIGEST if record is None else record.digest
        matches = hmac.compare_digest(hash_key(presented[0]), expected)
        if record is None or not matches or record.revoked:
            return None
        if record.expires_at is not None and self._clock() >= record.expires_at:
            return None
        return Principal(record.client, record.key_id, record.services, record.admin, record.metrics)
