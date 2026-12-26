# GateForge v0.2.0

GateForge's first public source release brings together an asynchronous Python API gateway, optional observability tooling, and a static dashboard demo with sample data.

- Authenticate callers with scoped API keys. Enforce per-client and per-service token buckets in memory or with Redis.
- Route to configured instances using round robin, weighted round robin, or least active requests. Health checks and circuit breakers govern eligibility. Failover is limited to one alternate for a bodyless safe request after connection establishment fails.
- Enable memory or Redis response caching per service. The gateway bypasses cache for credential-bearing requests and supports write invalidation and request coalescing.
- Observe traffic with structured logs, protected Prometheus metrics, worker analytics, an optional Grafana dashboard, and a private live dashboard.
- Run the offline demo independently. Its simulated requests run in the browser. The manual GitHub Pages workflow builds only this demo.

Existing URL-string upstream configuration is supported. Every proxy request requires a configured API key. Live deployments need operator-managed TLS, ingress and egress controls, and private administration routes. Rates in the benchmark report describe a bounded local workload.

See the [quick start](../README.md#quick-start), [compatibility notes](../README.md#compatibility-with-phase-1), [changelog](../CHANGELOG.md), and [benchmark report](BENCHMARKS.md).
