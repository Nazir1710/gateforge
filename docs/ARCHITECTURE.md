# Architecture

GateForge is one FastAPI application. Each concern lives in its own module and receives its collaborators from `create_app()`.

| Module | Responsibility | Depends on |
| --- | --- | --- |
| [`main.py`](../gateforge/main.py) | Wire dependencies, register routes, own the HTTP client and store lifecycles | everything below |
| [`config.py`](../gateforge/config.py) | Parse and validate environment or explicit settings before serving | `auth`, `ratelimit` types |
| [`access.py`](../gateforge/access.py) | Order the checks on each proxy request and map outcomes to HTTP | `auth`, `ratelimit`, `proxy` constants |
| [`auth.py`](../gateforge/auth.py) | Key format and hashing, authentication, service authorization | standard library |
| [`ratelimit.py`](../gateforge/ratelimit.py) | Choose buckets, define the store interface, build the decision | standard library |
| [`memory_store.py`](../gateforge/memory_store.py) | Process-local token buckets | `ratelimit` |
| [`redis_store.py`](../gateforge/redis_store.py) | Shared token buckets through a Lua script | `ratelimit`, `redis` (optional) |
| [`proxy.py`](../gateforge/proxy.py) | Bounded forwarding and header filtering | `config` path rules |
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
    I -- yes --> L[Validate path, read body, forward]
```

The order is deliberate:

- Authentication and authorization need no I/O and come first, so anonymous or forbidden traffic cannot hold a proxy slot or make the gateway read a body.
- Authorization precedes the existence check, so a restricted key learns nothing about other service names.
- Quota is charged inside the slot, so a busy gateway costs the caller nothing and concurrent store calls stay bounded.

`/health` is outside this route class and does no authentication or store access.

## State

| State | Where | Scope | Lost on |
| --- | --- | --- | --- |
| Upstream routes, key records, limits | Process memory, loaded at startup | Process | Reloaded on restart |
| Concurrency slots, HTTP connection pool | Process memory | Process | Restart |
| Buckets, `memory` backend | Process memory | Process | Restart |
| Buckets, `redis` backend | Redis hashes `gateforge:ratelimit:{client}[:service:name]` | All replicas | Redis data loss or expiry of a full bucket |

## Store interface

`RateLimitStore.consume(buckets)` atomically takes one token from every bucket or from none, and returns the tokens left in each. It raises `StoreUnavailable` when it cannot decide, and `access.py` turns that into `503`. `RateLimiter` computes headers from the returned token counts, so both stores report identically. A test contract in [`tests/support.py`](../tests/support.py) runs the same cases against each.

Tests inject a store, clocks, API key records, and an upstream transport through `create_app()`.

## Trust boundaries

- Operator configuration (routes, records, limits, Redis URL) is trusted but validated.
- Everything from the caller is untrusted. The gateway credential ends at the gateway.
- Redis is trusted: anyone who can write to it can reset or exhaust quotas. It holds client and service names and counters, never keys or hashes. Keep it private.
- Upstreams receive no client identity from the gateway and must still enforce their own policies.
