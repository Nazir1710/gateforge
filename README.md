# GateForge

[![GateForge verification](https://github.com/Nazir1710/gateforge/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Nazir1710/gateforge/actions/workflows/ci.yml)

GateForge is an MIT-licensed API gateway built with FastAPI and async HTTPX. It authenticates and meters clients, routes requests to operator-configured upstreams, and exposes protected operational metrics. The current version is **0.2.0**.

**Offline demo** [Open the sample-data dashboard](https://nazir1710.github.io/gateforge/).

[Quick start](#quick-start) · [Architecture](docs/ARCHITECTURE.md) · [Benchmarks](docs/BENCHMARKS.md) · [Tests](#development) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [v0.2.0 release](https://github.com/Nazir1710/gateforge/releases/tag/v0.2.0)

## Features

| Area | Capabilities |
| --- | --- |
| Access | Scoped API keys with expiry and revocation, per-client and per-service token buckets, and fail-closed Redis quotas |
| Routing | Round robin, weighted round robin, least active requests, active and passive health checks, bounded failover, and circuit breakers |
| Caching | Opt-in memory or Redis cache, credential bypass, request coalescing, and invalidation on writes |
| Observability | Request-correlated JSON logs, protected Prometheus metrics, worker analytics, and an optional Grafana dashboard |

**Stack.** Python 3.11+, FastAPI, Uvicorn, HTTPX, Redis, Docker Compose, Prometheus, Grafana, React, TypeScript, Vite, and GitHub Actions.

## Architecture

```mermaid
flowchart LR
    Client --> Gateway[FastAPI gateway]
    Gateway --> Access[API key, service permission, quota]
    Access --> Cache[Optional response cache]
    Cache --> Pool[Healthy upstream selection]
    Pool --> A[Upstream A]
    Pool --> B[Upstream B]
    Access -. Shared quota .-> QuotaRedis[(Redis)]
    Gateway -. Protected metrics .-> Monitor[Prometheus and Grafana]
```

[Request flow and trust boundaries](docs/ARCHITECTURE.md)

## Dashboard

The optional live dashboard shows services, upstream health, rate limits, and cache activity. Point live mode at a [single gateway worker](frontend/README.md#point-live-mode-at-one-worker). The offline demo uses simulated traffic and runs as a static site. The local gateway examples bind to loopback. Review TLS, ingress limits, egress rules, and private management routes before network deployment.

![Dashboard overview in live mode](docs/screenshots/overview.png)

[Sample-data screenshot](docs/screenshots/overview-sample.png) · [Upstream health screenshot](docs/screenshots/upstream-health.png) · [Dashboard guide](frontend/README.md)

## Local benchmarks

GateForge v0.2.0 candidate `f215685`, measured on 2026-12-26 UTC.

| Workload | Requests per second |
| --- | ---: |
| Direct upstream | 564.28–652.73 |
| Authenticated gateway forwarding | 334.16–339.18 |
| Redis quotas across two gateway processes | 307.93–366.59 |
| Uncached responses | 341.31–345.27 |
| Warm memory cache | 486.21–489.02 |

The loopback run used four concurrent clients, 1 KiB responses, and two three-second measurement windows per scenario on an Intel Core i5-8365U host. The short windows and variation in the direct control limit the comparison. The report includes the paired baseline, latency percentiles, and raw data. [Benchmark report](docs/BENCHMARKS.md)

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Proxy routes reject every request until at least one key is configured. Create one; only its hash goes into the gateway configuration.

```bash
python -m gateforge.keygen --client demo --service demo
```

Repeat `--service` to allow more services, and add `--expires-days N` for an expiring key. The command prints `api_key` (shown once, for the caller) and `record` (for the gateway). Put the record in a JSON array:

```bash
export GATEFORGE_API_KEYS='[{"id":"<id>","client":"demo","hash":"sha256:<hex>","services":["demo"]}]'
```

Run the sample upstream and gateway in two terminals with the virtual environment active. Export the variable in the gateway's terminal.

```bash
# Terminal 1
uvicorn examples.upstream:app --host 127.0.0.1 --port 8001
# Terminal 2
uvicorn gateforge.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers --no-access-log
```

```bash
curl -i -H 'X-API-Key: <api_key>' 'http://127.0.0.1:8000/proxy/demo/echo?message=hello'
curl 'http://127.0.0.1:8000/health'
```

OpenAPI is available at [the local `/docs` endpoint](http://127.0.0.1:8000/docs), where **Authorize** sets the key. `/health`, `/docs`, and `/openapi.json` need no key.

### Docker Compose

Compose runs the gateway, two sample upstreams, and two Redis servers (one for quotas, one for the cache). Create `.env` from the example, generate a key inside the image, and paste its record into `GATEFORGE_API_KEYS`.

```bash
cp .env.example .env
docker compose build
docker compose run --rm --no-deps gateway python -m gateforge.keygen --client demo \
  --service demo --service catalog --service resilient
# edit .env, then
docker compose up --wait
```

The gateway is published on `127.0.0.1:8000`. Redis and the demo upstreams stay on the Compose network. Neither Redis keeps data on disk. Send successive authenticated requests to `/proxy/demo/echo` and inspect `X-Demo-Instance` for `a` and `b`. `docker compose stop upstream` removes `a` from routing as health checks observe the failure. `docker compose start upstream` restores it after recovery checks pass.

The other two services use the same upstreams:

- `/proxy/catalog/echo` is cached. The first request shows `X-GateForge-Cache: MISS`, repeats show `HIT` with the same `X-Demo-Sequence`.
- `/proxy/resilient/flaky` fails with `503` on instance `a`. After two failures its circuit opens and every request goes to `b` until a trial is due two seconds later.

## Authentication and authorization

Send the key in the `X-API-Key` header. A key is `gf_<id>_<secret>`: the 16-character id is public and selects the record, and the secret holds 256 random bits. The gateway stores only a SHA-256 digest of the whole key. The header is removed before forwarding, so upstreams never receive it. `Authorization` and `Cookie` are forwarded unchanged.

Keep keys out of URLs. GateForge only accepts credentials in the header, and upstreams and other proxies can log forwarded URLs.

Configure records with `GATEFORGE_API_KEYS` (inline JSON) or `GATEFORGE_API_KEYS_FILE` (path to the same JSON), not both.

| Record field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | 16 lowercase hex characters from the key |
| `client` | yes | 1–64 letters, digits, `_`, `.`, `-`. Keys with the same client share one quota |
| `hash` | yes | `sha256:` followed by 64 hex characters |
| `services` | yes | Service names this key may call, `["*"]` for all, `[]` for none |
| `expires_at` | no | ISO 8601 with a time zone, such as `2027-06-30T00:00:00Z` |
| `revoked` | no | `true` rejects the key |
| `admin` | no | `true` grants cache administration, read-only analytics, and metrics access |
| `metrics` | no | `true` grants `/metrics`. Use `services: []` for a scrape-only key. |

Unknown or duplicated fields, duplicate ids, and malformed values stop startup. Omit `expires_at` for keys without an expiry. Expiry is checked on every request. **Records are read at startup**, so adding or revoking a key takes effect when every gateway process has restarted. To rotate, add a second key for the same client, move callers to it, then revoke the old one.

## Rate limiting

Each client has a token bucket: it starts full with `capacity` tokens, each admitted request takes one, and tokens return at `refill_rate` per second. A client can therefore burst up to `capacity` and then sustain `refill_rate`.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GATEFORGE_RATE_LIMIT_CAPACITY` | `20` | Burst size, 1 to 1,000,000 |
| `GATEFORGE_RATE_LIMIT_REFILL_RATE` | `10` | Tokens per second; may be fractional. An empty bucket must refill within a day |
| `GATEFORGE_SERVICE_RATE_LIMITS` | `{}` | JSON such as `{"demo":{"capacity":5,"refill_rate":1}}` |
| `GATEFORGE_RATE_LIMIT_BACKEND` | `memory` | `memory` or `redis` |
| `GATEFORGE_REDIS_URL` | none | Required for `redis`: `redis://`, `rediss://`, or `unix://` |

A service limit adds a second bucket per client for that service. A request must have a token in both, and it takes from both or neither. It limits each client separately; there is no shared cap across clients for a service. Rate limiting cannot be switched off.

Cached responses are charged like any other. Requests that reach the limiter are charged even if they later fail, for example on an invalid path or an upstream error. Requests answered with `401`, `403`, `404` for an unknown service, `405`, or the concurrency limit's `503` are not.

Responses that pass or fail the limiter carry these headers, describing the bucket closest to its limit. They replace upstream headers of the same names.

| Header | Meaning |
| --- | --- |
| `X-RateLimit-Limit` | Capacity of that bucket |
| `X-RateLimit-Remaining` | Whole tokens left |
| `X-RateLimit-Reset` | Seconds until that bucket is full again |
| `Retry-After` | On `429` only: seconds until a token is available. Other requests from the same client can take it first |

### Choosing a backend

`memory` needs no services, but each worker process and replica keeps its own buckets, so N processes allow roughly N times the limit, and a restart refills everything.

`redis` shares buckets between processes. Use Redis 7 or newer, install the driver with `python -m pip install -e '.[redis]'`, and set `GATEFORGE_RATE_LIMIT_BACKEND=redis` and `GATEFORGE_REDIS_URL`. A Lua script checks all of a request's buckets, checks write permissions before charging any of them, and updates them under one Redis execution using the server clock. Idle keys expire once their bucket would be full. The gateway's connection timeouts and retry policy take precedence over Redis URL options.

**If Redis cannot answer, the gateway fails closed** with `503` and `Retry-After: 1`, and forwards nothing. This covers refused connections, a 0.5-second timeout, and command errors such as out of memory. It does not retry, since a lost reply could mean the token was already taken. `/health` reports gateway liveness only and stays `200`.

Run Redis with `maxmemory-policy noeviction`: an evicted bucket comes back full. Limits also reset if Redis restarts without persistence or a failover loses recent writes.

## Routing and configuration

`/proxy/{service}/{path}` supports `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, and `OPTIONS`. GateForge looks up the logical service in `GATEFORGE_UPSTREAMS`, selects an instance, and appends the request path to its base path. It forwards the query, body, and end-to-end headers. The default mapping still points `demo` at `http://127.0.0.1:8001`.

```bash
export GATEFORGE_UPSTREAMS='{"demo":"http://127.0.0.1:8001","catalog":"https://catalog.example/v1"}'
```

Service objects can appear alongside URL strings. For example, this pool gives `127.0.0.1:8001` twice the share of `127.0.0.1:8002` while both are healthy.

```json
{
  "demo": {
    "strategy": "weighted_round_robin",
    "instances": [
      {"url": "http://127.0.0.1:8001", "weight": 2},
      "http://127.0.0.1:8002"
    ],
    "health_check": {"path": "/health", "interval": 5, "timeout": 1,
                     "failure_threshold": 2, "recovery_threshold": 2}
  }
}
```

| Strategy | Behavior |
| --- | --- |
| `round_robin` | Cycle through healthy instances in configured order. Default. |
| `weighted_round_robin` | Use smooth weighted round robin. Integer weights range from 1 to 1000 and default to 1. |
| `least_active` | Pick the instance with the fewest active upstream requests. Rotate ties. |

Use a trusted operator-controlled JSON object. Service names may contain ASCII letters, digits, underscores, and hyphens. Base URLs accept HTTP or HTTPS and an optional port and path. Credentials, queries, fragments, and ambiguous base paths are rejected during app construction. `{}` disables upstream routing. Decoded proxy paths reject dot segments, backslashes, percent signs, semicolons, control characters, and a leading slash within the forwarded suffix. Clients may receive upstream redirects. GateForge uses configured destinations and ignores ambient HTTP proxy variables.

The shared client pools connections and relays caller cookies and repeated upstream `Set-Cookie` headers without storing cookies between requests. GateForge strips `Forwarded`, `X-Forwarded-*`, `X-Real-IP`, and common URL rewrite headers supplied by clients. The downstream HTTP server supplies `Date` and `Server`. Upstream services should apply their own authorization and trust policies to forwarded application headers.

A service object accepts `instances`, `strategy`, `health_check`, `circuit_breaker`, and `cache`. A plain URL string gets none of the last three.

### Health and failover

Service objects probe `GET /health` by default, relative to each instance's base path. Customize `health_check.path`, `interval`, `timeout`, `failure_threshold`, and `recovery_threshold`. Interval and timeout are seconds (0.1 to 3600) and thresholds are counts (1 to 100). The `jitter` fraction defaults to `0.2` and accepts `0` to `0.5`. It staggers the first checks by up to that fraction of the interval and varies subsequent delays by plus or minus that fraction. A probe succeeds on a `2xx` status. Foreground network failures and upstream `502`, `503`, and `504` also count as failures. Consecutive failures remove a backend, and only consecutive successful probes restore it. Legacy URL strings and an explicit `"health_check": null` leave active checks and health-based exclusion disabled. State is local to each worker.

The gateway charges quota once, before choosing a backend. An empty-body `GET`, `HEAD`, or `OPTIONS` can try one different healthy instance after an upstream connection error or connection timeout. Read and write failures, protocol failures, and HTTP responses end the attempt without replay. Both attempts share the same 15-second upstream deadline. `/health` remains a gateway liveness check and publishes no upstream inventory.

## Circuit breakers

Every instance of a service object has its own circuit breaker in each worker. It is on by default with these values; set `"circuit_breaker": null` to disable it.

```json
{"orders": {"instances": ["http://127.0.0.1:8001", "http://127.0.0.1:8002"],
            "circuit_breaker": {"failure_threshold": 5, "recovery_timeout": 30,
                                "half_open_max_requests": 1, "failure_statuses": [500, 502, 503, 504]}}}
```

| State | Traffic | Leaves when |
| --- | --- | --- |
| `CLOSED` | Normal | `failure_threshold` consecutive failures (1–100) open it |
| `OPEN` | None | `recovery_timeout` seconds pass (0.1–3600) and a request arrives |
| `HALF_OPEN` | Up to `half_open_max_requests` trials at once (1–16) | The first trial to report closes or reopens it |

| Outcome of an attempt | Counts as |
| --- | --- |
| Connection error or timeout, upstream network or protocol error, read or write timeout, any configured `failure_statuses` | Failure |
| The 15-second upstream deadline expiring, if this attempt had at least half of it | Failure |
| Other completed HTTP responses | Success, resets the count |
| Caller disconnect, shutdown, full connection pool, invalid path, response over the size limit | Neither |

A circuit breaker and a health check are separate, and an instance receives requests only when **both** allow it:

| | Health check | Circuit breaker |
| --- | --- | --- |
| Evidence | Scheduled probes and real traffic | Real traffic only |
| Recovers by | Successful probes | A successful trial request |
| Typical catch | An instance that is down, even when idle | An instance that answers probes but fails requests |

A passing probe never closes a circuit, and a closed circuit does not make an unhealthy instance eligible. Open instances are skipped and the others keep serving. If no instance may be tried, the gateway answers `503` without reading the body or sending anything: `No healthy upstream instances`, or `Upstream circuit open` with `Retry-After`. Breakers add no attempts: the single safe failover described above is still the only retry.

`failure_statuses` defaults to `[502, 503, 504]`. Include `500` for services where it signals instance failure. An empty list leaves transport-based breaker failure detection in place. This setting does not change passive health classification, response status passthrough, or retry eligibility.

## Response caching

Caching is off unless a service object has a `cache` entry:

```json
{"catalog": {"instances": ["http://127.0.0.1:8001"],
             "cache": {"ttl": 30, "scope": "client", "max_entry_bytes": 262144}}}
```

| Field | Default | Meaning |
| --- | --- | --- |
| `ttl` | required | Longest time an entry is served, 0.1–86400 seconds |
| `scope` | `client` | `client` keeps entries separate for each client name. `shared` lets all authorized clients of the service use one entry |
| `max_entry_bytes` | `262144` | Larger responses are served and not stored (up to 4 MiB) |
| `credential_headers` | `[]` | Additional upstream header names that bypass cache reads and writes, regardless of value or cache scope. Names are case-insensitive. |

Use `shared` only when the upstream's answer does not depend on who asks. GateForge sends upstreams no caller identity, so two callers share an entry only when they send identical forwarded requests.

| Variable | Default | Meaning |
| --- | --- | --- |
| `GATEFORGE_CACHE_BACKEND` | `memory` | `memory` or `redis` |
| `GATEFORGE_CACHE_REDIS_URL` | none | Required for `redis` |
| `GATEFORGE_CACHE_MAX_BYTES` | `33554432` | Total size of the in-memory cache, per process, up to 1 GiB. Least recently used entries are evicted |

### What is cached

A **request** takes part only if it is a `GET` without a body and passes the cache eligibility checks. `Authorization`, `Cookie`, `Proxy-Authorization`, `Range`, `If-*`, `Upgrade`, and `Cache-Control: no-store` bypass the cache. Common credential fields such as `X-Auth-Token`, `X-Access-Token`, `X-Session-Token`, `X-Client-Secret` and `X-Amz-Security-Token` also bypass it. Add every service-specific credential field to `credential_headers` or leave the service uncached. The gateway consumes `X-API-Key` itself. Keep URLs with credentials and application-personalized resources out of shared caches.

A **response** is stored only if it is a `200` that fits the size limit, has a well-formed `Cache-Control` if it sends one, and has no `Set-Cookie`, `Content-Range`, `Cache-Control: private`, `no-store` or `no-cache`, `Pragma: no-cache`, `Vary: *`, or non-identity `Content-Encoding`.

It is kept for the shortest of `ttl` and the upstream's `s-maxage`, `max-age`, or `Expires`, minus its `Age`. **A response with no freshness headers is kept for `ttl`**, so enable caching only for services where that is safe, and have the upstream mark personal responses `private` or `no-store`.

The cache key covers the service, its instance list and cache policy, the client (in `client` scope), the method, path, query string, and every header forwarded upstream. Any forwarded header named by `Vary` is therefore already part of the key. GateForge consumes `X-Request-ID` locally, keeping it outside upstream requests and cache keys.

#### Request directives

| The caller sends | The gateway | Upstream receives the header | `X-GateForge-Cache` |
| --- | --- | --- | --- |
| `max-age=N` | Accepts an entry at most N whole seconds old, else fetches and stores | No | `HIT` or `MISS` |
| `no-cache`, `Pragma: no-cache` | Fetches and stores | No | `MISS` |
| `no-store` | Takes no part | Yes, unchanged | `BYPASS` |
| A malformed `Cache-Control` field | Takes no part, as it may hide `no-store` | Yes, unchanged | `BYPASS` |
| Any other directive, or an unusable `max-age` | Fetches and stores, as for `no-cache` | No | `MISS` |
| Any other `Pragma` | Ignores it | No | `HIT` or `MISS` |

Limits of this subset:

- **Directives are not passed through.** [RFC 9111 §5.2](https://www.rfc-editor.org/rfc/rfc9111.html#section-5.2) requires proxies to forward them. GateForge consumes them on cacheable requests so that the key covers exactly what was forwarded, and one caller's directive text cannot shape a reply stored for others. So an upstream cache or CDN behind the gateway does not see `no-cache` and may answer from its own copy.
- `only-if-cached` does not produce `504`; the upstream is asked. `min-fresh` and `max-stale` are not evaluated.
- Ages are whole seconds, so `max-age=0` can still accept an entry less than one second old. Send `no-cache` to force a fetch.

Authentication, authorization, and rate limiting happen before the lookup. Replies from a cached service, though not gateway errors, carry `X-GateForge-Cache`: `HIT` (with `Age`), `MISS`, or `BYPASS`. A fresh entry is served even when no instance is reachable.

Identical misses in one worker are coalesced: one asks the upstream and the others wait for it, within their 15-second deadline. They receive its reply only if it was eligible for storing; otherwise each asks for itself.

### Invalidation

- A `POST`, `PUT`, `PATCH`, or `DELETE` through the gateway attempts to invalidate every entry for the service before replying. This applies to `4xx` responses because an application can report an error after changing state. Pre-request connection failure or the absence of an eligible instance skips invalidation.
- An administrator can drop a service's entries, as below.
- Writes that bypass the gateway are not seen. The `ttl` bounds how stale an entry can be.

### Changing cache policy on several replicas

Configuration is read at startup. Replicas with different policies for one service **are not a supported configuration**: each still applies its own rules to its own callers, so a replica on the old policy keeps caching what the new one would refuse.

What the gateway guarantees during an overlap is narrow. A change to a service's instances, `ttl`, `scope`, `max_entry_bytes` or `credential_headers` changes its keys, so neither side reads the other's entries. Writes and invalidation still reach both.

To change a policy safely:

1. Stop routing to the old replicas, or stop them, before the new ones serve. If an old replica must never cache again, for example after adding a missing credential header, do not overlap at all.
2. Start the new configuration everywhere.
3. With the `redis` backend, `DELETE /admin/cache/{service}` once. Entries under the old keys are unreachable and expire by their TTL.

Turning caching off and on again reuses the same keys, and writes made while it was off are not seen. Invalidate the service after turning it back on. The `memory` backend starts empty with each process. Upgrading from a build without policy in the key starts with a cold cache.

```bash
python -m gateforge.keygen --client ops --admin
curl -H 'X-API-Key: <admin_key>' http://127.0.0.1:8000/admin/cache
curl -X DELETE -H 'X-API-Key: <admin_key>' http://127.0.0.1:8000/admin/cache/catalog
```

`GET` returns `hits`, `misses`, `bypasses`, `stores`, `coalesced`, and `errors` for each cached service, counted by the worker that answers. A coalesced request is also counted as a miss. `DELETE` returns `204`. These routes need a record with `"admin": true` (`"services": ["*"]` is not enough) and are not rate limited, so keep them off public ingress.

### Cache backends and failures

`memory` is private to each process: replicas fill their own caches, and invalidation reaches only the process that handled the write. `redis` shares entries and invalidation. Install the `redis` extra and give it **its own Redis server** with a `maxmemory` limit and `maxmemory-policy allkeys-lru`. A cache filling the limiter's `noeviction` Redis would make every request fail.

**If the cache Redis cannot answer, requests go to the upstream** (`X-GateForge-Cache: BYPASS`). Each Redis cache operation is bounded to 0.25 seconds. The limiter still fails closed. After a failed invalidation, the worker that handled the write bypasses the cache for that service and keeps retrying, even without traffic. That pending retry is held in memory and lost if the worker exits. Other workers can serve an old entry until the invalidation succeeds or the TTL expires. Use short TTLs or turn caching off for services that require stronger freshness. [How invalidation works](docs/ARCHITECTURE.md#caching)

### Not supported

Revalidation (`ETag`, `Last-Modified`), expired-entry fallback, range requests, caching `HEAD` or any status other than `200`, `CDN-Cache-Control` and `Surrogate-Control`, per-path rules, and invalidating a single URL.

## Observability and administrative analytics

GateForge writes one JSON completion record per HTTP request at `INFO`, with `WARNING` for 5xx and `ERROR` for unexpected application errors. Circuit changes produce separate records identified by service and an ordinal such as `backend-1`. Set `GATEFORGE_LOG_LEVEL` to `DEBUG`, `INFO`, `WARNING`, `ERROR` or `OFF`. A single canonical UUID-form `X-Request-ID` is accepted. Missing, duplicate, or malformed values receive a new UUID. The ID is echoed in the response. GateForge records the normalized method, service, status, duration, backend ID, cache result, retries, and error category. The structured logger omits request URLs, headers, bodies, and exception text. Keep raw access logs disabled as shown in the launch command and in Compose. Configure any additional ingress or third-party logging independently.

| Endpoint | Required key | Response |
| --- | --- | --- |
| `GET /health` | none | Gateway liveness and version |
| `GET /metrics` | `metrics: true` or `admin: true` | Prometheus text exposition |
| `GET /admin/analytics/overview` | `admin: true` | Worker version, uptime, readiness, service and backend counts, traffic, cache and quota totals |
| `GET /admin/analytics/services` | `admin: true` | Service snapshots, including upstreams and circuit states |
| `GET /admin/analytics/services/{service}` | `admin: true` | One service snapshot, or `404` |
| `GET /admin/analytics/health` | `admin: true` | Liveness, readiness, reason, version and uptime. Returns `503` while unready. |

Analytics use `schema_version: 1` and `scope: "worker"`. The service schema includes `service`, `strategy`, `requests`, `rate_limit`, `cache` (nullable), and `upstreams`. `requests` contains `completed`, `errors` (5xx), and counts by status class. `rate_limit` contains allowed, rejected, and unavailable decisions. Upstreams expose an ordinal `id`, health, routability, circuit state, active requests, attempts and failures. OpenAPI describes the JSON schemas. These are current state and cumulative counts since worker startup. Readiness requires a live proxy key, a routable service with a successful initial probe where configured, and a bounded Redis rate-limiter connectivity check when that backend is used. Cache availability does not gate readiness. Keep administrative and monitoring routes on private ingress.

| Metric family (`gateforge_` prefix) | Purpose |
| --- | --- |
| `http_requests_started_total`, `http_active_requests`, `http_requests_total` | Arrivals, active requests, and completions by method, service and status class |
| `http_request_duration_seconds` | Request latency histogram, in seconds |
| `upstream_requests_total`, `upstream_healthy`, `health_checks_total` | Per-instance attempts and outcomes, health gauge and probe outcomes |
| `auth_failures_total`, `rate_limit_requests_total` | Access rejections and quota decisions |
| `cache_requests_total`, `cache_operations_total` | Hit, miss and bypass decisions, stores, coalescing and errors |
| `circuit_state`, `circuit_transitions_total`, `failover_total` | One-hot breaker state, transitions, and alternate attempts and outcomes |
| `redis_operation_failures_total` | Failures by store and operation |

Metrics use one registry per worker. Only configured service names, ordinal backend IDs, and fixed categories become labels. An empty `service` identifies requests outside an authorized, configured proxy route. The scrape itself is included in active requests and is counted as a completion after its response. For fleet aggregation, run one worker per gateway target and scrape each target separately. Sum `rate()` across targets for counters, and aggregate histogram buckets by `le` before applying `histogram_quantile()`. A single target behind multiple Uvicorn workers sees whichever worker answers that scrape. Analytics likewise report the answering worker.

### Optional monitoring profile

Create a dedicated scrape key with `python -m gateforge.keygen --client prometheus --metrics`. Add its `record` to `GATEFORGE_API_KEYS` alongside the normal caller and admin records. Write only the scrape key itself (without a newline) to `monitoring/secrets/metrics-api-key` and a strong Grafana password to `monitoring/secrets/grafana-admin-password`. Use an operator-owned directory with mode `0700`. Local Compose mounts the files into non-root containers, so allow the container users to read the mounted files, for example using mode `0444` inside the private directory. The directory is ignored by Git. File locations can be overridden with `GATEFORGE_METRICS_KEY_FILE` and `GATEFORGE_GRAFANA_PASSWORD_FILE`.

```bash
docker compose --profile monitoring up --build --wait
```

Prometheus is available on `127.0.0.1:9090` and Grafana on `127.0.0.1:3000`. Sign into Grafana as `admin` with the provisioned password and open **GateForge Overview**. Generate sample traffic through the gateway to populate the panels. The core gateway and its Compose services run independently of the profile.

## Limits and failure responses

Each worker admits up to 16 concurrent proxy requests, including response delivery. It buffers up to 2 MiB per inbound body and 4 MiB per upstream body, measured in transmitted bytes. Body upload has a 10-second deadline and the upstream exchange has a 15-second deadline. HTTPX also applies separate connect (3 s), read and write (10 s each), and pool wait (2 s) timeouts.

| Status | Gateway condition |
| --- | --- |
| `400` | Invalid proxy path or query, or a disconnect during upload |
| `401` | Missing, invalid, expired, or revoked API key (one message for all) |
| `403` | The key may not call this service, whether or not it exists |
| `404` | Unknown service, for a key that would be allowed to call it |
| `405` | Unsupported method on a proxy route |
| `408` | Request body deadline exceeded |
| `413` | Request body exceeds 2 MiB |
| `429` | Rate limit exceeded |
| `502` | Upstream connection, protocol, or read failure, or response too large |
| `503` | Worker or connection pool is at capacity, the rate limit store is unavailable, or every instance is unhealthy or has an open circuit |
| `504` | Upstream deadline or HTTPX network timeout |

Gateway-generated errors are JSON objects with a `detail` string. Unauthenticated requests are not rate limited. Use ingress connection and request limits to absorb floods. Buffered proxying is intended for bounded HTTP messages.

## Compatibility with Phase 1

The route and method contract is unchanged, with these differences for callers and operators:

- Service objects now have a circuit breaker unless it is set to `null`.
- An upstream's `X-GateForge-Cache` header is removed, and cached services consume `Cache-Control` and `Pragma` on cacheable requests.
- Every `/proxy` request, including `OPTIONS`, needs a configured API key.
- `X-API-Key` is consumed by the gateway. An upstream that expects its own `X-API-Key` from callers will not receive it.
- Callers are rate limited by default, and `X-RateLimit-*` response headers belong to the gateway.

## Development

```bash
python -m unittest discover -s tests -v
```

The suite includes in-process ASGI tests and a live loopback HTTP test. Redis server tests are skipped unless a server is named:

```bash
python -m pip install -e '.[redis]'
docker run --rm -d --name gateforge-test-redis -p 127.0.0.1:6379:6379 redis:7-alpine
GATEFORGE_TEST_REDIS_URL=redis://127.0.0.1:6379/0 GATEFORGE_REQUIRE_REDIS=1 \
  python -m unittest discover -s tests -v
docker stop gateforge-test-redis
```

Use a disposable Redis server. Tests isolate bucket keys by prefix, exercise script-cache reload, and create and remove a temporary ACL identity. GitHub Actions runs the suite on Python 3.11 and 3.12 with Redis and runs a separate default-install job. The Compose smoke test below starts a disposable project on loopback and checks health-based routing, caching with invalidation and a cache outage, circuit breaking and recovery, and a shared Redis quota across two gateway containers.

```bash
python3 tests/compose_smoke.py
python3 tests/monitoring_smoke.py
```

For the dashboard, use Node 22.24.0 and Chrome. With GateForge installed in the root virtual environment, run:

```bash
cd frontend
nvm use
npm ci
npm run lint && npm run typecheck && npm test
npm run build && npm run build:demo && npm run e2e
npm run build:pages && npm run e2e:demo
```

Use the [manual acceptance lab](docs/MANUAL_TESTING.md) to start both dashboards, monitoring, and two local gateways with reproducible fault and recovery scenarios.

See the [contribution guide](CONTRIBUTING.md), [security policy](SECURITY.md), [roadmap](docs/ROADMAP.md), and [changelog](CHANGELOG.md).

## Development acknowledgement

GateForge was developed with AI assistance, including Claude. The commit history records that assistance where applicable.
