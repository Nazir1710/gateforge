# Changelog

## Unreleased

- Consolidated the public release documentation and moved personal study and portfolio notes out of the working tree.
- Documented AI assistance and excluded local agent and AWS configuration from Git.

## v0.2.0

### Pre-release review

- Fixed the dashboard for services named like built-in object properties. `constructor` or `toString` broke pages, and `__proto__` wrote onto `Object.prototype`.
- The dashboard accepts service names of any length, matching the gateway. It refused names over 64 characters.
- A malformed `Cache-Control` field now keeps a request or response out of the cache. Before, a garbled `no-store` or `private`, such as `ext=1 private`, could be stored.
- Cache keys now include the service's cache policy, so replicas that share Redis but differ in policy no longer read each other's entries. The first run after upgrading starts with a cold cache. Mixed-policy deployments remain unsupported.
- Documented that the live dashboard needs a single-worker gateway for coherent readings.
- Internal: restructured proxy forwarding around a typed result for each upstream attempt, typed the state that request handlers share, and removed TCP connection counters that nothing read. The HTTP API and OpenAPI document are unchanged.

### Release readiness

- Added a loopback-only Compose acceptance lab with repeatable routing, shared quota, cache isolation, failure and recovery, dashboard, and monitoring scenarios.
- Fixed the Grafana cache-hit and 5xx percentage axes, kept upstream health and circuit-state series on a binary scale, and verified a 50% cache hit ratio through the provisioned datasource.
- Extended the offline browser check to verify a cache MISS after invalidation under the GitHub Pages subpath.
- Aligned gateway and dashboard release metadata and added a manual GitHub Pages workflow for the offline demo at `/gateforge/`.

- Contained upstream documents on the dashboard origin in Vite development and preview. The playground now caps response previews while reading them.
- Validated nested analytics types at runtime and checked types, enums, and required fields against OpenAPI in browser integration. Verified the offline build's static-only network behavior.
- Pinned frontend CI to the tested Node release and aligned engine support with the dependency toolchain.
- Added the bounded benchmark suite, measured loopback results, portfolio write-up, contributor and security guides, GitHub templates, and release checklist.

### Phase 6 · dashboard

- Added `frontend/`: a React and TypeScript dashboard with overview, services, upstream health, API playground, rate limiting, cache and documentation pages, dark and light themes.
- Live mode reads the existing analytics, metrics, cache and proxy endpoints with keys held in memory. A labelled sample-data mode and a sample-only static build need no gateway.
- Added unit tests, a Chrome end-to-end test against a real gateway, and a `frontend` CI job.
- No gateway code, API or dependency changed.

### Phase 5 · observability and Phase 4 audit

- Added protected Prometheus exposition, per-worker request and backend measurements, correlated JSON logs, administrative analytics and readiness, and a scrape-only key grant.
- Added an optional loopback-only Prometheus and Grafana Compose profile with provisioned dashboard, file-based credentials, and a live smoke test.
- Cache requests bypass on common credential fields and on configured service-specific credential fields. Redis fills now check the generation atomically, and background repair retries failed invalidations. Writes returning `4xx` can invalidate when the upstream might have applied them.
- Added configurable breaker failure statuses, service and backend IDs in circuit transition logs, and bounded startup and interval jitter for health probes.

### Phase 4: caching and circuit breakers

Behavior changes:

- Service objects have a circuit breaker by default (5 consecutive failures, 30-second recovery). Set `"circuit_breaker": null` to disable it. URL-string routes are unchanged.
- Cached services consume `Cache-Control` and `Pragma` on cacheable requests instead of forwarding them.
- An upstream's `X-GateForge-Cache` header is removed.

Added:

- Opt-in per-service response caching with a byte-bounded LRU or a Redis backend, client or shared scope, TTL, request coalescing, invalidation on writes, and `X-GateForge-Cache`.
- `/admin/cache` statistics and invalidation for keys marked `admin`, and `keygen --admin`.
- A circuit breaker per upstream instance with half-open trials, and `503` with `Retry-After` when circuits block every healthy instance.
- A separate cache Redis, sample cached and breaker services, and caching and breaker checks in the Compose smoke test.

Fixed:

- An unexpected error inside one health probe cancelled the lifespan task group and closed the upstream HTTP client, so every proxy request answered `500` while `/health` stayed `200`. The probe now records a failure and continues.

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
