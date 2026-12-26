# Phase 5 · Observability and operational analytics

## Observability fundamentals

Observability is the ability to infer system behavior from its outputs. A useful starting workflow is to notice rising errors or latency in metrics, narrow the affected service or upstream, and then inspect a correlated completion event.

| Signal | Answers | GateForge example |
| --- | --- | --- |
| Metrics | How much, how often, and over what time? | Counts by status class and a distribution of request durations |
| Logs | What happened on this operation? | A JSON completion record with method, service, backend, status, and request ID |
| Traces | How did this operation move through processes and where did it spend time? | A request ID can help look up related edge events. There is no span exporter or distributed trace context in this phase. |

### Counters, gauges, and histograms

A **counter** rises as events occur and resets when its worker restarts. Prometheus `rate()` handles resets when it derives a per-second rate. A **gauge** can move in either direction, such as active requests or the one-hot circuit state. A **histogram** places observations in cumulative buckets and exports `_count` and `_sum` as well. In the gateway, latency covers the time from ASGI entry to request completion, including auth, quota, cache, upstream exchange, and downstream response delivery. [Prometheus metric types](https://prometheus.io/docs/concepts/metric_types/)

**P50** is the median. **P95** and **P99** describe the upper tail. A P95 of 200 ms means approximately 95% of observations were at or below 200 ms in the selected window. This example is illustrative. Histograms estimate percentiles within buckets, so the bucket layout affects resolution. Aggregate bucket rates by `le` before estimating a fleet percentile. An average of per-worker P99s is not a fleet P99. [Prometheus histograms](https://prometheus.io/docs/practices/histograms/)

### Prometheus, Grafana, and cardinality

Prometheus pulls samples from `/metrics` on a schedule. `up` describes scrape success, while `gateforge_upstream_healthy` describes the worker's view of an origin. Prometheus stores time series. Grafana queries them and displays the provisioned dashboard. The core gateway needs neither monitoring process to serve traffic. [Prometheus jobs and instances](https://prometheus.io/docs/concepts/jobs_instances/), [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/)

Each unique label combination is a separate series. URLs, query strings, API keys, client identities, and correlation IDs introduce unbounded cardinality. GateForge uses operator-configured service names, backend ordinals, fixed methods and statuses, and fixed outcome categories. Keep request IDs in logs where a time series is unnecessary. The same service and backend labels can appear on multiple targets, so retain Prometheus `instance` when investigating divergent circuit or health states.

The analytics API serves snapshots of one process. It is suitable for current state, lifetime counters, and uptime. It cannot answer time-window questions without a data store. For reliable multi-replica scraping, assign one worker to each target. Multiple workers behind one listening address expose whichever worker handles the scrape.

## Correlation and redaction

The request middleware accepts one canonical UUID-form `X-Request-ID` and replaces any other input with a generated UUID. It returns the ID to the caller and includes it in the UTC JSON record. The proxy consumes the field locally, leaving upstream requests and the cache key independent of it. A circuit transition carries service and ordinal backend identification. Readiness and Redis errors use fixed categories.

Redaction starts by selecting safe fields from trusted application state. GateForge's structured records omit headers, path and query text, bodies, and exception messages. Rolling a plain-text log through substitutions later is unreliable because credentials can appear under application-specific names. Container commands disable raw access logs. Other reverse proxies, HTTP client debugging, infrastructure logs, and upstreams require their own policies. A correlation ID groups evidence and does not authenticate a caller.

## Liveness, readiness, RED, and USE

Liveness answers whether the process can respond. The public `/health` does no external I/O. Readiness answers whether a worker can take useful new traffic. The protected analytics health endpoint checks that at least one configured service can route, an authorized live key exists, initial probe evidence is present where configured, and the rate-limit Redis can answer a bounded ping. Ping checks connectivity, so quota command or ACL errors can still surface on a real request. Optional cache failure does not remove the worker from service.

- **RED** stands for rate, errors, and duration. Watch HTTP request rate, the share of 5xx completions, and p50/p95/p99 duration for a service. Rate-limit rejections have a separate policy signal.
- **USE** stands for utilization, saturation, and errors. Active requests and admission errors can indicate gateway pressure. For CPU, memory, or network utilization, use host or container measurements. This dashboard has gateway signals and no host exporters.

An **SLI** is a measured indicator such as the fraction of eligible requests completed without a 5xx. An **SLO** sets its target and time window. The **error budget** is the permitted bad fraction over that window. For a hypothetical 99.9% availability target, the budget is 0.1% of eligible requests. Define eligibility and exclusions before measuring. No target or benchmark has been established by the starter dashboard.

## Phase 4 audit decisions

- Credential-bearing requests should reach the origin for fresh authorization. Cache eligibility bypasses common credential names and supports an additive service list. Disable caching when the service's credentials or personalization rules are unknown.
- Redis generation checks and conditional fills solve the in-flight write race. A failed invalidation marks the service dirty locally, and a background task retries. A replica can still serve an old entry during the outage, and a worker restart loses its pending repair. TTL remains the backstop. An atomic database commit plus durable invalidation event would require upstream cooperation. Pre-invalidating without a write barrier can still let another worker cache old data during the mutation.
- A `500` can be a route error or an infrastructure symptom. Operators can add it to breaker classification where it is meaningful. This preserves independent health checking and connection-only safe failover. Circuit logs identify the instance without revealing its URL.
- Startup and recurring jitter spread probes across a fleet. It reduces synchronized load at the cost of a small increase or decrease around the configured interval.

## Source walkthrough

1. [`ObserveRequests`](../../gateforge/observability.py) sets the request context, injects the response ID, and finishes timing in `finally`.
2. [`ProxyRoute`](../../gateforge/access.py) records access and quota decisions. [`exchange()`](../../gateforge/proxy.py) records one event per upstream attempt and only counts a retry after leasing an alternate.
3. [`WorkerMetrics`](../../gateforge/metrics.py) keeps bounded counters and cumulative histogram buckets, and renders Prometheus text without a monitoring SDK.
4. [`analytics.py`](../../gateforge/analytics.py) gives administrators typed snapshots and protects readiness. The scrape route also permits a dedicated metrics grant.
5. [`ResponseCache`](../../gateforge/cache.py) handles dirty revisions and repair. [`RedisCache`](../../gateforge/redis_cache.py) checks generations atomically at fill time. [`CircuitBreaker`](../../gateforge/circuit.py) and [`health.py`](../../gateforge/health.py) report bounded signals independently.
6. [`monitoring_smoke.py`](../../tests/monitoring_smoke.py) exercises two authenticated proxy requests, checks real Prometheus samples, then queries them via Grafana's provisioned data source.

## Interview questions

| Level | Question | Topics to cover |
| --- | --- | --- |
| Basic | Which signal tells you that latency has risen, and which identifies an individual request? | Histogram or dashboard, then a correlated log |
| Basic | Why is active request count a gauge? | It rises and falls as work enters and leaves |
| Basic | How does readiness differ from liveness? | Traffic eligibility versus process response |
| Intermediate | Why avoid a request ID in a Prometheus label? | New series per request, memory, and query costs |
| Intermediate | What does a high P99 with a stable P50 tell you? | The slow tail changed while typical requests did not |
| Intermediate | Why include a cache hit in client quota and gateway latency? | It is still an authorized, metered incoming request |
| Advanced | How do you aggregate latency across replicas? | Apply a rate to cumulative buckets, sum by `le`, then use `histogram_quantile()` |
| Advanced | What can go wrong with distributed invalidation after a successful origin write? | Failed coordination, stale replica reads, and durable upstream event requirements |
| Advanced | How would you define and investigate an error budget burn? | Define eligible traffic, SLI, target and window, then compare fast and slow burn rates |
| Advanced | Why keep retries, breaker failures, and gateway 5xx as separate metrics? | A recovered attempt can be a backend error and a successful client response |
