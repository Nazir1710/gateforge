# GateForge v0.2.0

GateForge's first public source release brings together an asynchronous Python API gateway, optional observability tooling, and a static dashboard demo with sample data.

- Authenticate callers with scoped API keys. Enforce per-client and per-service token buckets in memory or with Redis.
- Route to configured instances using round robin, weighted round robin, or least active requests. Health checks and circuit breakers govern eligibility. Failover is limited to one alternate for a bodyless safe request after connection establishment fails.
- Enable memory or Redis response caching per service, with client isolation by default. Redis shares cache entries and invalidation across gateways. Request coalescing is worker-local. The gateway bypasses the cache for configured and common upstream credential headers.
- Observe traffic with structured logs, protected Prometheus metrics, worker analytics, a provisioned Grafana dashboard with 0–100% cache-hit and 5xx panels, and a private live dashboard. The live dashboard needs a single-worker gateway for coherent readings.
- Run the offline demo independently. Its simulated requests run in the browser. The manual GitHub Pages workflow builds only this demo. [Open the offline dashboard](https://nazir1710.github.io/gateforge/)

Existing URL-string upstream configuration is supported. Every proxy request requires a configured API key. Live deployments need operator-managed TLS, ingress and egress controls, and private administration routes. Rates in the benchmark report describe a bounded local workload.

Local verification on `f215685` passed 237 backend tests with Redis and 83 frontend unit tests. The loopback acceptance lab exercised overlapping requests, fail-closed Redis quotas, cross-replica invalidation, and the offline playground. The benchmark comparison was recorded on 2026-12-26 UTC and uses short local runs. [Benchmark report](BENCHMARKS.md#v020-release-verification)

GateForge's opt-in cache implements a documented subset of HTTP caching and consumes some request directives locally. The live dashboard needs one worker for coherent readings. A failed distributed invalidation can leave a stale replica entry until repair or TTL expiry. Mixed-policy rolling deployments are unsupported. [Cache directive behavior and rollout guidance](../README.md#request-directives)

See the [quick start](../README.md#quick-start), [manual acceptance guide](MANUAL_TESTING.md), [compatibility notes](../README.md#compatibility-with-phase-1), [changelog](../CHANGELOG.md), and [benchmark report](BENCHMARKS.md).
