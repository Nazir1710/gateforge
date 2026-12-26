# Roadmap

GateForge is a backend portfolio project. Each phase should include tests and an implementation note with concepts, trade-offs, key functions, and interview questions. Use measured results for any performance claims.

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Reverse proxy | Implemented | Fixed upstream routing, validated configuration, pooled async HTTP, bounded buffering and deadlines, header and cookie handling, liveness and OpenAPI, regression tests, local Docker sample, and GitHub Actions test matrix. [Phase 1 notes](learning/phase-01.md) |
| 2. Access policies | Implemented | Hashed API keys with expiry and revocation, per-service authorization, per-client and per-service token buckets in memory or Redis, fail-closed store handling, and a documented error contract. [Phase 2 notes](learning/phase-02.md) |
| 3. Upstream resilience | Next | Weighted load balancing, upstream health checks, and circuit breakers. |
| 4. Observability and caching | Planned | Structured logs, Prometheus metrics, explicit cache policy, and load tests. |
| 5. Release review | Planned | Review deployment, ingress and egress controls, operational documentation, and release verification. Any public demo must use fixed sample upstreams and restricted functionality. |

Phase 3 should keep the Phase 2 order of checks, so that retries or failover never skip authorization or charge a caller twice, and should decide whether health and breaker state is per process or shared.

## Deferred from Phase 2

These are not scheduled. Pick them up when a deployment needs them.

- Reload or a shared store for keys, so revocation does not need a restart.
- A rate limit shared by all clients of a service, and per-client limit overrides.
- Limits on unauthenticated traffic, at the ingress or in the gateway.
- Redis Cluster, Sentinel, TLS, and ACL configurations have not been tested.
