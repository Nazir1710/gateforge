# GateForge

GateForge is a Python 3.11+ API gateway built with FastAPI, Uvicorn, and async HTTPX. It authenticates and meters requests, then routes them to a healthy instance of an operator-configured service. It supports per-client token buckets in memory or Redis, three load-balancing strategies, and bounded failover. It is intended for local development and trusted networks. TLS termination, ingress limits, and deployment review are still to come.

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
uvicorn gateforge.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

```bash
curl -i -H 'X-API-Key: <api_key>' 'http://127.0.0.1:8000/proxy/demo/echo?message=hello'
curl 'http://127.0.0.1:8000/health'
```

OpenAPI is available at [the local `/docs` endpoint](http://127.0.0.1:8000/docs), where **Authorize** sets the key. `/health`, `/docs`, and `/openapi.json` need no key.

### Docker Compose

Compose runs the gateway, two sample upstreams, and Redis. Create `.env` from the example, generate a key inside the image, and paste its record into `GATEFORGE_API_KEYS`.

```bash
cp .env.example .env
docker compose build
docker compose run --rm --no-deps gateway python -m gateforge.keygen --client demo --service demo
# edit .env, then
docker compose up --wait
```

The gateway is published on `127.0.0.1:8000`. Redis and the demo upstreams stay on the Compose network. Redis keeps no data on disk. Send successive authenticated requests to `/proxy/demo/echo` and inspect `X-Demo-Instance` for `a` and `b`. `docker compose stop upstream` removes `a` from routing as health checks observe the failure. `docker compose start upstream` restores it after recovery checks pass.

## Authentication and authorization

Send the key in the `X-API-Key` header. A key is `gf_<id>_<secret>`: the 16-character id is public and selects the record, and the secret holds 256 random bits. The gateway stores only a SHA-256 digest of the whole key. The header is removed before forwarding, so upstreams never receive it. `Authorization` and `Cookie` are forwarded unchanged.

Never put a key in a URL: query strings are not accepted as credentials, but they are forwarded upstream and appear in access logs.

Configure records with `GATEFORGE_API_KEYS` (inline JSON) or `GATEFORGE_API_KEYS_FILE` (path to the same JSON), not both.

| Record field | Required | Meaning |
| --- | --- | --- |
| `id` | yes | 16 lowercase hex characters from the key |
| `client` | yes | 1–64 letters, digits, `_`, `.`, `-`. Keys with the same client share one quota |
| `hash` | yes | `sha256:` followed by 64 hex characters |
| `services` | yes | Service names this key may call, `["*"]` for all, `[]` for none |
| `expires_at` | no | ISO 8601 with a time zone, such as `2027-06-30T00:00:00Z` |
| `revoked` | no | `true` rejects the key |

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

Requests that reach the limiter are charged even if they later fail, for example on an invalid path or an upstream error. Requests answered with `401`, `403`, `404` for an unknown service, `405`, or the concurrency limit's `503` are not.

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

### Health and failover

Service objects probe `GET /health` by default, relative to each instance's base path. Customize `health_check.path`, `interval`, `timeout`, `failure_threshold`, and `recovery_threshold`. Interval and timeout are seconds (0.1 to 3600) and thresholds are counts (1 to 100). A probe succeeds on a `2xx` status. Foreground network failures and upstream `502`, `503`, and `504` also count as failures. Consecutive failures remove a backend, and only consecutive successful probes restore it. Legacy URL strings and an explicit `"health_check": null` leave active checks and health-based exclusion disabled. State is local to each worker.

The gateway charges quota once, before choosing a backend. An empty-body `GET`, `HEAD`, or `OPTIONS` can try one different healthy instance after an upstream connection error or connection timeout. Read and write failures, protocol failures, and HTTP responses end the attempt without replay. Both attempts share the same 15-second upstream deadline. `/health` remains a gateway liveness check and publishes no upstream inventory.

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
| `503` | Worker or connection pool is at capacity, the rate limit store is unavailable, or the service has no healthy instances |
| `504` | Upstream deadline or HTTPX network timeout |

Gateway-generated errors are JSON objects with a `detail` string. Unauthenticated requests are not rate limited. Use ingress connection and request limits to absorb floods. Buffered proxying is intended for bounded HTTP messages.

## Changes from Phase 1

The route and method contract is unchanged, with these differences for callers and operators:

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

Use a disposable Redis server. Tests isolate bucket keys by prefix, exercise script-cache reload, and create and remove a temporary ACL identity. GitHub Actions runs the suite on Python 3.11 and 3.12 with Redis and runs a separate default-install job. The Compose smoke test below starts a disposable project on loopback, stops and restarts a demo upstream, and verifies a shared Redis quota across two gateway containers.

```bash
python3 tests/compose_smoke.py
```

See the [architecture](docs/ARCHITECTURE.md), [roadmap](docs/ROADMAP.md), learning notes for [Phase 1](docs/learning/phase-01.md), [Phase 2](docs/learning/phase-02.md), and [Phase 3](docs/learning/phase-03.md), and the [changelog](CHANGELOG.md).
