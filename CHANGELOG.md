# Changelog

## Unreleased

### Phase 3 · upstream resilience

- Added service pools with round robin, smooth weighted round robin, and least active requests. Existing URL-string routes still work.
- Added per-worker request and TCP connection tracking, active probes, passive failure detection, configurable health thresholds, and `503` when a service has no healthy instance.
- Added one failover attempt for empty-body safe methods after connection establishment fails. Authorization, quota, and the total upstream deadline apply to the incoming request.
- Give the downstream server ownership of `Date` and `Server` while preserving repeated end-to-end fields such as `Set-Cookie`.
- Hardened Phase 2 Redis response validation, connection options, corrupt state handling, TTL after clock rollback, and write-permission checks before charging buckets. Redis 7 is required. Invalid explicit key expiry and quota configuration now fail at startup.
- Added multiple Compose upstreams, a two-gateway Redis and recovery smoke test, and strategy, failover, and health lifecycle tests.

### Phase 2: access policies

Breaking:

- Every `/proxy` request now needs an `X-API-Key` header matching a configured record. With no records configured, all proxy requests return `401`.
- `X-API-Key` is no longer forwarded upstream.
- Callers are rate limited by default (burst 20, 10 per second), and `X-RateLimit-*` headers from upstreams are replaced.

Added:

- Hashed API keys with per-service permissions, expiry, and revocation, plus `python -m gateforge.keygen`.
- Per-client token buckets with optional per-service limits, `429` responses, `Retry-After`, and rate-limit headers.
- A store interface with in-memory and Redis implementations. Redis updates are atomic and failures return `503`. The client is the optional `redis` extra.
- Redis in Docker Compose, `.env.example`, architecture and Phase 2 notes, and CI jobs for Redis, the default install, and the Compose stack.

Changed:

- Moved `ProxyRoute` from `proxy.py` to `access.py`. Phase 1 tests now send a test key; their assertions are unchanged.

### Phase 1: reverse proxy

- Isolated caller cookies while retaining pooled upstream connections. Validated destination URLs at startup and rejected ambiguous path forms before forwarding.
- Added upload and upstream deadlines, per-worker admission control, and early rejection of oversized bodies. Added `Via` on forwarded requests and corrected body and header semantics for `HEAD`, `204`, `205`, and `304`.
- Added config and proxy regressions and a live loopback pooling test. Tightened CI token permissions and added HTTP health checks for both Compose services, with the gateway starting after the sample upstream is healthy.
