# GateForge portfolio notes

GateForge is an MIT-licensed API gateway built to demonstrate backend engineering. It authenticates and meters clients, routes requests to operator-configured upstreams, and exposes protected operational measurements. The optional dashboard has a private live mode and a separate offline demo with sample data.

## Verified capabilities and decisions

| Area | Implementation and evidence |
| --- | --- |
| Access control | Hashed API keys, service permissions, separate admin and scrape roles, and token bucket quotas. Local tests exercised one quota across two gateway workers using Redis and checked that a missing Redis connection fails closed. |
| Proxy resilience | Async HTTPX connection pooling, bounded request and response bodies, three balancing strategies, active and passive health, and per-instance circuit breakers. Failover is bounded to one alternate for a bodyless safe request after connection establishment fails. |
| Response caching | Opt-in memory or Redis cache, credential bypass, in-worker request coalescing, and conditional generation-based fills. Cache outages bypass storage. A failed distributed invalidation can leave a stale replica entry until repair or expiry. |
| Observability | Request-correlated JSON logs, bounded Prometheus labels, readiness, and read-only worker analytics. The Compose smoke test exercised protected scraping and a provisioned Grafana dashboard with live samples. |
| Dashboard | React and TypeScript with runtime analytics contract validation. Chrome verified direct document containment in dev and preview, and static-only networking in the offline demo. |

The gateway uses Python, FastAPI, Uvicorn, HTTPX, and optional Redis. Docker Compose reproduces the local stack. Prometheus and Grafana are optional. Authentication and quota checks run once before cache lookup and backend selection. Sharing quota state in Redis and keeping health and metrics worker-local make the consistency and aggregation boundaries explicit. [Architecture](ARCHITECTURE.md)

## Locally verified release checks

- 237 backend tests passed with Redis on Python 3.11 and 3.12. All 237 also passed on Python 3.11 with the minimum supported Redis client. The clean install without the Redis extra passed 194 tests and skipped 43 Redis-dependent tests.
- 83 frontend unit tests passed. Lint, type checks, both production builds, and Chrome integration passed on Node 22.24.0. Clean Python and npm installs, Compose, the monitoring smoke test, and workflow linting passed locally.
- At concurrency four with 1,024-byte responses on one local i5-8365U host, basic authenticated forwarding measured 543.6–553.0 req/s. The warm memory cache measured 689.5–692.8 req/s and the paired uncached route measured 456.1–461.2 req/s. Across the two stopped-instance windows, the surviving origin served all 2,723 requests successfully. These were two short loopback windows per scenario. [Method, raw data, and latency percentiles](BENCHMARKS.md)

## Resume bullets

- Built a FastAPI and async HTTPX API gateway with scoped API keys, atomic Redis token-bucket quotas, health-aware load balancing, circuit breakers, and bounded failover.
- Implemented opt-in response caching, structured request logs, Prometheus metrics, and protected analytics, verified through 237 backend tests and local Docker integration.
- Built a reproducible loopback benchmark and measured 690–693 req/s for warm cache hits versus 456–461 req/s uncached at concurrency four with 1 KiB responses.

## Interview discussion

- Why does the quota store fail closed while the cache bypasses an outage? What does each choice protect?
- Which connection errors allow a retry, and what can a read timeout tell you about whether a write happened?
- What prevents a concurrent stale Redis fill from overwriting a fresh value? What freshness guarantee remains during an invalidation outage?
- How do health checks and circuit breakers use different observations? Why can a healthy probe coexist with an open circuit?
- How do you aggregate per-worker Prometheus latency histograms, and why is an average of worker percentiles misleading?
- What does the local benchmark count as an error, and what changes when the client and origin move off loopback?

## Future work

Public production operation, hosted CI results, multi-replica historical analytics, durable cache invalidation, and external ingress or egress deployment were outside the local verification. See the [roadmap](ROADMAP.md) and [release checklist](RELEASE.md).
