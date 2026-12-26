# GateForge v0.2.0

GateForge's first public source release brings together an asynchronous Python API gateway, optional observability tooling, and a static dashboard demo with sample data.

- Authenticate callers with scoped API keys. Enforce per-client and per-service token buckets in memory or with Redis.
- Route to configured instances using round robin, weighted round robin, or least active requests. Health checks and circuit breakers govern eligibility. Failover is limited to one alternate for a bodyless safe request after connection establishment fails.
- Enable memory or Redis response caching per service, with client isolation by default. Redis shares cache entries and invalidation across gateways. Request coalescing is worker-local. The gateway bypasses the cache for configured and common upstream credential headers.
- Observe traffic with structured logs, protected Prometheus metrics, worker analytics, a provisioned Grafana dashboard with 0–100% cache-hit and 5xx panels, and a private live dashboard. The live dashboard needs a single-worker gateway for coherent readings.
- Run the offline demo independently. Its simulated requests run in the browser. The manual GitHub Pages workflow builds only this demo.

Existing URL-string upstream configuration is supported. Every proxy request requires a configured API key. Live deployments need operator-managed TLS, ingress and egress controls, and private administration routes. Rates in the benchmark report describe a bounded local workload.

The loopback acceptance lab covers actual overlapping requests, fail-closed Redis quotas, cache invalidation across gateway replicas, and the offline playground. Failed distributed cache invalidation can leave a stale entry until repair or TTL expiry. The lab's Prometheus target is the primary worker, and the live dashboard reads worker-local analytics.

See the [quick start](../README.md#quick-start), [manual acceptance guide](MANUAL_TESTING.md), [compatibility notes](../README.md#compatibility-with-phase-1), [changelog](../CHANGELOG.md), and [benchmark report](BENCHMARKS.md).
