# Architecture

GateForge is one FastAPI application. `create_app()` builds access policies and service definitions at construction, then starts the clients, store, backend pools, and health monitors in the application lifespan.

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
| [`proxy.py`](../gateforge/proxy.py) | Bounded forwarding, header filtering, passive observations, and failover | `balancing`, `config` |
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
    I -- yes --> L[Validate path and buffer bounded body]
    L --> P{Healthy backend?}
    P -- no --> Q[503 unavailable]
    P -- yes --> R[Lease and issue the upstream request]
    R --> S{Safe method, empty body, pre-request connection failure?}
    S -- yes --> T[Try one different healthy backend if available]
    S -- no --> V[Relay response or return gateway error]
    T --> V
```

The order is deliberate:

- Authentication and authorization need no I/O and come first, so anonymous or forbidden traffic cannot hold a proxy slot or make the gateway read a body.
- Authorization precedes the existence check, so a restricted key learns nothing about other service names.
- Quota is charged inside the slot, so a busy gateway costs the caller nothing and concurrent store calls stay bounded.

`/health` is outside the proxy route class. It reports process liveness and performs no store or probe I/O. It exposes no inventory, addresses, or health transitions. The proxy checks for an empty healthy set before reading the body and again when it needs a lease.

## Selection, health, and failover

`BackendPool.lease()` filters healthy candidates, calls the strategy, and increments the selected backend's active-request counter. This sequence contains no `await` and runs on one worker event loop. The synchronous lease context decrements the counter when the exchange completes, raises, or is cancelled. Round robin advances a cursor, smooth weighted round robin maintains one score per instance, and least active uses round robin for ties.

The probe task group checks each configured endpoint with `GET` and accepts `2xx` only. Probe concurrency is bounded across the worker and the production probe client owns a separate connection pool. Transport failures and upstream `502`, `503`, or `504` also update foreground health. A state transition increments a generation so a delayed result from an earlier health state cannot undo it. Only successful active checks recover an excluded instance. A legacy URL route has no configured probe and continues to return its upstream result on each request.

The proxy allows one alternate for a bodyless `GET`, `HEAD`, or `OPTIONS` if establishment of the first connection failed before a response stream opened. The same upstream deadline wraps both exchanges. HTTP status failures, response reads, protocol errors, and writes can signal health problems. The gateway returns their outcome to the caller without replay. Admission and both quota charges happen once before the request can acquire a backend lease.

HTTPX pools foreground TCP connections by origin. Internal counters record attempts, active exchanges, and completed or failed TCP opens for each instance. HTTPX owns idle socket lifecycle. A reused connection produces no new TCP-open event, and its exchange still counts as a request. `Date` and `Server` come from the downstream HTTP server. The proxy preserves legal repeated end-to-end headers.

## State

| State | Where | Scope | Lost on |
| --- | --- | --- | --- |
| Service definitions, key records, limits | Process memory, loaded at startup | Worker | Reloaded on restart |
| Strategy cursors, active exchanges, probe status, TCP event counters | Process memory | Worker and instance | Restart |
| Concurrency slots, request and probe HTTP connection pools | Process memory | Worker | Restart |
| Buckets, `memory` backend | Process memory | Process | Restart |
| Buckets, `redis` backend | Redis hashes `gateforge:ratelimit:{client}[:service:name]` | All replicas | Redis data loss or expiry of a full bucket |

## Store interface

`RateLimitStore.consume(buckets)` takes one token from every bucket during an admitted request, or from none during a rejected request. The in-memory implementation runs without yielding and the Redis implementation uses Lua to prevent interleaving between replicas. The script checks bucket state and permissions for every write before changing any bucket. Redis scripts do not provide rollback for arbitrary failures. Store errors and invalid replies become `StoreUnavailable` and then `503`. `RateLimiter` computes headers from the returned counts, and the same store contract tests run against both implementations.

Tests inject a store, clocks, API key records, and separate request and probe transports through `create_app()`. The live HTTP test starts two Uvicorn origins and restarts one. The Compose smoke test exercises a published loopback gateway, two demo instances, and quota sharing with a second gateway container.

## Trust boundaries

- Operator configuration (routes, records, limits, Redis URL) is trusted but validated.
- Everything from the caller is untrusted. The gateway credential ends at the gateway.
- Redis is trusted: anyone who can write to it can reset or exhaust quotas. It holds client and service names and counters, never keys or hashes. Keep it private.
- Upstreams receive no client identity from the gateway and must still enforce their own policies.
