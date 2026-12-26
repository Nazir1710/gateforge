# Roadmap

GateForge is a backend portfolio project. Each phase should include tests and an implementation note with concepts, trade-offs, key functions, and interview questions. Use measured results for any performance claims.

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Reverse proxy | Implemented | Fixed upstream routing, validated configuration, pooled async HTTP, bounded buffering and deadlines, header and cookie handling, liveness and OpenAPI, regression tests, local Docker sample, and GitHub Actions test matrix. [Phase 1 notes](learning/phase-01.md) |
| 2. Access policies | Implemented | Hashed API keys with expiry and revocation, per-service authorization, per-client and per-service token buckets in memory or Redis, fail-closed store handling, and a documented error contract. [Phase 2 notes](learning/phase-02.md) |
| 3. Upstream resilience | Implemented | Round robin, smooth weighted round robin, least active requests, active and passive health, bounded safe failover, and a multi-upstream Compose smoke test. [Phase 3 notes](learning/phase-03.md) |
| 4. Caching and circuit breakers | Implemented | Opt-in response caching in memory or Redis with invalidation and request coalescing, and a circuit breaker per upstream instance. [Phase 4 notes](learning/phase-04.md) |
| 5. Observability | Next | Structured logs, Prometheus metrics, and load tests. |
| 6. Release review | Planned | Review deployment, ingress and egress controls, operational documentation, and release verification. Any public demo must use fixed sample upstreams and restricted functionality. |

Phase 5 can build on per-worker backend health, active request, and TCP connection counters, circuit state transitions, and cache counters. Record measurements before choosing performance targets.

## Deferred from Phase 4

Not scheduled.

- Revalidation with `ETag` or `Last-Modified`, and serving stale entries during upstream failure.
- Per-path cache rules and invalidating a single URL.
- Sharing circuit state or coalescing across workers.
- Error-rate or latency-based circuit thresholds. The breaker counts consecutive failures only.

## Deferred from Phase 2

These are not scheduled. Pick them up when a deployment needs them.

- Reload or a shared store for keys, so revocation does not need a restart.
- A rate limit shared by all clients of a service, and per-client limit overrides.
- Limits on unauthenticated traffic, at the ingress or in the gateway.
- Redis Cluster, Sentinel, and TLS deployments remain unverified. Redis 7 ACL failure handling is covered by the store tests.
