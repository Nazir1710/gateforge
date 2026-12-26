# Architecture

GateForge is one FastAPI application. `create_app()` builds access policies and service definitions at construction, then starts the clients, stores, backend pools, and health monitors in the application lifespan. Shutdown stops the probes and cache repair before closing their collaborators.

| Module | Responsibility | Depends on |
| --- | --- | --- |
| [`main.py`](../gateforge/main.py) | Wire dependencies, register routes, own HTTP clients, stores, and health tasks | application modules |
| [`config.py`](../gateforge/config.py) | Parse and validate service, key, and rate-limit settings before serving | `auth`, `balancing`, `ratelimit` types |
| [`access.py`](../gateforge/access.py) | Order the checks on each proxy request and map outcomes to HTTP | `auth`, `ratelimit`, `proxy` constants |
| [`auth.py`](../gateforge/auth.py) | Key format and hashing, authentication, service authorization | standard library |
| [`ratelimit.py`](../gateforge/ratelimit.py) | Choose buckets, define the store interface, build the decision | standard library |
| [`memory_store.py`](../gateforge/memory_store.py) | Process-local token buckets | `ratelimit` |
| [`redis_store.py`](../gateforge/redis_store.py) | Shared token buckets through a Lua script | `ratelimit`, `redis` (optional), Redis 7+ server |
| [`balancing.py`](../gateforge/balancing.py) | Backend state, atomic event-loop leases, and interchangeable selection policies | HTTPX URL types |
| [`health.py`](../gateforge/health.py) | Bounded asynchronous probes and their lifecycle | `balancing`, `config` |
| [`circuit.py`](../gateforge/circuit.py) | Per-instance circuit breaker state machine | standard library |
| [`proxy.py`](../gateforge/proxy.py) | Cache-aside flow, bounded forwarding, header filtering, outcome classification, and failover | `balancing`, `cache`, `config` |
| [`cache_policy.py`](../gateforge/cache_policy.py) | What may be cached, for how long, and under which key. Pure functions | standard library |
| [`cache.py`](../gateforge/cache.py) | Store interface, lookups, request coalescing, invalidation, and counters | `cache_policy` |
| [`memory_cache.py`](../gateforge/memory_cache.py) | Byte-bounded process-local LRU | `cache` |
| [`redis_cache.py`](../gateforge/redis_cache.py) | Shared cache entries | `cache`, `redis_store`, `redis` (optional) |
| [`admin.py`](../gateforge/admin.py) | Cache statistics and invalidation for administrator keys | `auth` |
| [`observability.py`](../gateforge/observability.py) | ASGI request timing, correlation IDs, completion logs, and best-effort hooks | Starlette, `metrics` |
| [`metrics.py`](../gateforge/metrics.py) | Bounded worker counters, histograms, Prometheus text and aggregate views | standard library |
| [`analytics.py`](../gateforge/analytics.py) | Protected read-only analytics, runtime readiness, and `/metrics` | `admin`, FastAPI, Pydantic |
| [`keygen.py`](../gateforge/keygen.py) | Command-line key creation | `auth`, `config` |

## Request flow

```mermaid
flowchart TD
    A["/proxy/{service}/{path}"] --> B{Supported method?}
    B -- no --> M[405]
    B -- yes --> C{Valid API key?}
    C -- no --> U[401]
    C -- yes --> D{Key allows service?}
    D -- no --> F[403]
    D -- yes --> E{Service configured?}
    E -- no --> N[404]
    E -- yes --> G{Free proxy slot?}
    G -- no --> H[503 busy]
    G -- yes --> I{Token in every bucket?}
    I -- store error --> J[503 unavailable]
    I -- no --> K[429]
    I -- yes --> L[Validate path]
    L --> CA{Fresh cache entry for this request?}
    CA -- yes --> HIT[Reply from cache]
    CA -- no --> P{Backend healthy and circuit not open?}
    P -- no --> Q[503 unavailable]
    P -- yes --> B2[Buffer bounded body]
    B2 --> CO{Same miss already in flight?}
    CO -- yes --> W[Wait for it]
    W -- reply was storable --> HIT
    W -- otherwise --> R
    CO -- no --> R[Lease and issue the upstream request]
    R --> S{Safe method, empty body, pre-request connection failure?}
    S -- yes --> T[Try one different routable backend if available]
    S -- no --> V[Record outcome, store if eligible, invalidate after a write]
    T --> V
```

The order is deliberate:

- Authentication and authorization need no I/O and come first, so anonymous or forbidden traffic cannot hold a proxy slot or make the gateway read a body.
- Authorization precedes the existence check, so a restricted key learns nothing about other service names.
- Quota is charged inside the slot, so a busy gateway costs the caller nothing and concurrent store calls stay bounded.
- The cache is consulted only after all of the above, so a hit can never skip a permission or a quota. It comes before backend availability, so a fresh entry outlives its upstreams.

`/health` is outside the proxy route class. It reports process liveness and performs no store or probe I/O. It exposes no inventory, addresses, or health transitions. The proxy checks for an empty routable set before reading the body and again when it needs a lease.

## Selection, health, and failover

`BackendPool.lease()` filters candidates that are healthy and whose circuit accepts requests, calls the strategy, and increments the selected backend's active-request counter. This sequence contains no `await` and runs on one worker event loop. The synchronous lease context decrements the counter when the exchange completes, raises, or is cancelled. Round robin advances a cursor, smooth weighted round robin maintains one score per instance, and least active uses round robin for ties.

The probe task group checks each configured endpoint with `GET` and accepts `2xx` only. Probe concurrency is bounded across the worker and the production probe client owns a separate connection pool. Transport failures and upstream `502`, `503`, or `504` also update foreground health. A state transition increments a generation so a delayed result from an earlier health state cannot undo it. Only successful active checks recover an excluded instance. A legacy URL route has no configured probe and continues to return its upstream result on each request.

The proxy allows one alternate for a bodyless `GET`, `HEAD`, or `OPTIONS` if establishment of the first connection failed before a response stream opened. The same upstream deadline wraps both exchanges. HTTP status failures, response reads, protocol errors, and writes can signal health problems. The gateway returns their outcome to the caller without replay. Admission and both quota charges happen once before the request can acquire a backend lease.

HTTPX pools foreground TCP connections by origin. Internal counters record attempts, active exchanges, and completed or failed TCP opens for each instance. HTTPX owns idle socket lifecycle. A reused connection produces no new TCP-open event, and its exchange still counts as a request. `Date` and `Server` come from the downstream HTTP server. The proxy preserves legal repeated end-to-end headers.

## Circuit breakers

Each backend holds a `CircuitBreaker` beside its health flag. They are independent: probes move only health, and the breaker sees only real traffic. `lease()` requires both. An attempt takes a `Permit`, which records at most one outcome. An attempt that ends without one, such as a cancelled half-open trial, returns its trial place. Every transition bumps a generation, so a result that started in an earlier state is dropped. Selection, permit, and transitions have no `await` between check and change.

## Caching

`forward()` implements cache-aside. `cache_policy` decides eligibility and lifetime; `ResponseCache` coordinates a `CacheStore`; the upstream is asked only on a miss. The key hashes exactly what would be forwarded, plus the service's instance list and cache policy and, in `client` scope, the client name.

Each service has a random generation token. A write invalidates by replacing the token. A Redis fill checks the current generation and writes its entry in one Lua script, so a pre-invalidation fill cannot replace an entry in the new generation. Eviction of a generation key creates a new token and makes prior entries miss.

Coalescing is a map of in-flight futures in one worker, keyed by service, key, and generation. A local revision check also prevents reuse when an invalidation was requested during the flight. Requested invalidations mark a service dirty before I/O, and reads bypass while it is dirty. A lifespan task retries dirty invalidations at roughly one-second intervals. Other replicas can serve old values until rotation commits or TTL expires. This is best-effort cache freshness with a TTL bound, and external writes need their own invalidation or a shorter TTL.

Credential-bearing requests bypass lookup and storage. `cache_policy` checks a built-in conservative header set and operator additions before consulting either cache backend. GateForge consumes correlation IDs at the edge, so they do not split cache keys or get cached in replies.

## Observability and analytics

The ASGI middleware starts an active request gauge on entry and records status class and latency when the response completes or the request terminates. Its private context carries a validated or generated UUID and only bounded routing outcome fields. `access.py` owns authentication and quota events, `proxy.py` owns attempt and failover events, and the health and breaker paths own probe and transition events. Redis adapters report failures with fixed store and operation names.

Metrics, counters, cache statistics and health state belong to the answering worker. Prometheus assigns a target identity at scrape time. The gateway adds no client or URL identifiers to samples. One worker per scrape target makes reset handling and aggregation straightforward. Counter rates can be summed across targets, histogram bucket rates are aggregated before quantiles, and circuit/health gauges retain per-target context when workers disagree.

The analytics API uses the existing `admin` grant and versioned Pydantic schemas. `/metrics` accepts an administrator or a dedicated scrape grant with no proxy or cache privileges. `/health` publishes basic liveness. The protected analytics health endpoint evaluates configured access, service availability, initial probe evidence, and a short rate-store ping. It exposes fixed reason codes, and cache failure does not block readiness. Analytics report only process-lifetime totals and current state. Prometheus provides time series when the optional monitoring profile is running.

## Dashboard

`frontend/` is a separate single-page application. It adds no gateway code or endpoint.

```mermaid
flowchart LR
    B[Browser pages] --> S{GatewaySource}
    S -- live --> P[Same-origin forwarder: Vite or nginx]
    P --> A["/admin/analytics, /metrics (admin key)"]
    P --> X["/proxy/{service}/{path} (proxy key)"]
    S -- sample --> D[In-browser sample data, no network]
```

Pages depend on one interface, so live and sample data render through the same components. `LiveSource` is the only code that sends a key. The sample-only build omits it and disallows network connections through CSP. The dashboard trusts the gateway for every permission decision and receives only instance ordinals in analytics. Vite dev and preview force proxied documents to downloads, apply a response-level sandbox, and strip browser-control headers. The playground uses a bounded text preview. Direct gateway clients retain the API's normal upstream semantics. Details are in the [dashboard guide](../frontend/README.md).

## State

| State | Where | Scope | Lost on |
| --- | --- | --- | --- |
| Service definitions, key records, limits | Process memory, loaded at startup | Worker | Reloaded on restart |
| Strategy cursors, active exchanges, probe status, TCP event counters | Process memory | Worker and instance | Restart |
| Concurrency slots, request and probe HTTP connection pools | Process memory | Worker | Restart |
| Circuit breaker states, cache counters, in-flight misses, pending invalidations | Process memory | Worker | Restart |
| Metrics and JSON analytics counters | Process memory | Worker | Restart |
| Scraped time series and provisioned dashboard preferences | Optional local Compose volumes | Monitoring stack | Volume removal or retention |
| Cache entries, `memory` backend | Process memory | Process | Restart, expiry, or eviction |
| Cache entries, `redis` backend | Redis strings `gateforge:cache:{service}:*` | All replicas | Redis data loss, expiry, or eviction |
| Buckets, `memory` backend | Process memory | Process | Restart |
| Buckets, `redis` backend | Redis hashes `gateforge:ratelimit:{client}[:service:name]` | All replicas | Redis data loss or expiry of a full bucket |

## Store interface

`RateLimitStore.consume(buckets)` takes one token from every bucket during an admitted request, or from none during a rejected request. The in-memory implementation runs without yielding and the Redis implementation uses Lua to prevent interleaving between replicas. The script checks bucket state and permissions for every write before changing any bucket. Redis scripts do not provide rollback for arbitrary failures. Store errors and invalid replies become `StoreUnavailable` and then `503`. `RateLimiter` computes headers from the returned counts, and the same store contract tests run against both implementations.

`CacheStore.lookup()`, `put()`, and `invalidate()` form the second seam, with one contract test run against both backends. A cache error becomes `CacheUnavailable`, which means "carry on without the cache", the opposite of the limiter's policy.

Tests inject a store, a cache store, clocks, API key records, and separate request and probe transports through `create_app()`. The live HTTP test starts two Uvicorn origins and restarts one. The Compose smoke test exercises a published loopback gateway, two demo instances, the Redis cache, a circuit breaker, and quota sharing with a second gateway container.

## Trust boundaries

- Operator configuration (routes, records, limits, Redis URL) is trusted but validated.
- Everything from the caller is untrusted. The gateway credential ends at the gateway.
- Redis is trusted: anyone who can write to it can reset or exhaust quotas. It holds client and service names and counters, never keys or hashes. Keep it private.
- The cache Redis is trusted more: anyone who can write to it can forge responses, and response bodies are stored there unencrypted. Entries are a JSON header plus raw bytes, so reading one cannot execute code. Keep it private and separate from the limiter's.
- Cache administration and analytics need a record marked `admin`. Metrics also accept a scrape-only key. Keep all of these endpoints off public ingress. The Compose monitoring UIs bind to loopback, and scrape/Grafana credentials are mounted from ignored local files.
- Structured events contain fixed fields rather than raw request data. The bundled launch command disables raw Uvicorn access logging. Apply compatible log redaction at each ingress and upstream independently.
- Upstreams receive no client identity from the gateway and must still enforce their own policies.
