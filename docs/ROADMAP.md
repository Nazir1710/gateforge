# Roadmap

GateForge is a backend portfolio project. See the [architecture guide](ARCHITECTURE.md) for implementation and trade-offs, and the [changelog](../CHANGELOG.md) for changes by phase.

| Phase | Status | Scope |
| --- | --- | --- |
| 1. Reverse proxy | Implemented | Fixed upstream routing, validated configuration, pooled async HTTP, bounded buffering and deadlines, header and cookie handling, liveness and OpenAPI, regression tests, local Docker sample, and GitHub Actions test matrix. |
| 2. Access policies | Implemented | Hashed API keys with expiry and revocation, per-service authorization, per-client and per-service token buckets in memory or Redis, fail-closed store handling, and a documented error contract. |
| 3. Upstream resilience | Implemented | Round robin, smooth weighted round robin, least active requests, active and passive health, bounded safe failover, and a multi-upstream Compose smoke test. |
| 4. Caching and circuit breakers | Implemented | Opt-in response caching in memory or Redis with invalidation and request coalescing, and a circuit breaker per upstream instance. |
| 5. Observability | Implemented | Correlated JSON logs, bounded Prometheus metrics, authenticated worker analytics and readiness, optional Grafana stack, and Phase 4 audit fixes. |
| 6. Dashboard | Implemented | React dashboard with live and sample-data modes over the existing endpoints, a restricted API playground, unit and browser tests, and same-origin and static hosting instructions. |
| 7. Release review | Published | Verified backend and browser tests, Docker monitoring, dependency and history scans, and [reproducible benchmarks](BENCHMARKS.md). The [release guide](RELEASE.md) links to the published v0.2.0 release, hosted CI and offline Pages deployment. |

Record workload-specific measurements before choosing performance targets. Distributed tracing, historical analytics APIs, and fleet-wide readiness are deferred. The public demo is a separate offline build and uses simulated traffic.

## Deferred from Phase 6

Not scheduled.

- Showing configured quotas, cache policy and backend types would need the gateway to report them.
- Live mode from another origin would need a deliberate CORS policy in the gateway.
- Browser checks in Firefox and Safari.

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
