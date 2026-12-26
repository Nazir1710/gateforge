# GateForge

GateForge is a Python 3.11+ API gateway built with FastAPI, Uvicorn, and async HTTPX. Version 0.1.0 provides a Phase 1 reverse proxy for local development and trusted networks. Keep the listener private while proxy routes are unauthenticated.

## Quick start

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

Run the sample upstream and gateway in two terminals with the virtual environment active.

```bash
# Terminal 1
uvicorn examples.upstream:app --host 127.0.0.1 --port 8001
# Terminal 2
uvicorn gateforge.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

```bash
curl 'http://127.0.0.1:8000/proxy/demo/echo?message=hello'
curl 'http://127.0.0.1:8000/health'
```

OpenAPI is available at [the local `/docs` endpoint](http://127.0.0.1:8000/docs). `/health` reports gateway liveness. The Docker Compose sample is a separate way to run both services locally.

```bash
docker compose up --build
```

Compose starts the gateway once the upstream is healthy and publishes the gateway on `127.0.0.1:8000`. Use `docker compose up --build --wait` to wait for both containers to pass their HTTP health checks.

## Routing and configuration

`/proxy/{service}/{path}` supports `GET`, `HEAD`, `POST`, `PUT`, `PATCH`, `DELETE`, and `OPTIONS`. GateForge looks up the service in `GATEFORGE_UPSTREAMS`, appends the requested path to the configured base path, and forwards the query, body, and end-to-end headers. It relays the upstream status and response headers after filtering connection-specific fields. The default mapping points `demo` at `http://127.0.0.1:8001`.

```bash
export GATEFORGE_UPSTREAMS='{"demo":"http://127.0.0.1:8001","catalog":"https://catalog.example/v1"}'
```

Use a trusted operator-controlled JSON object. Keys may contain ASCII letters, digits, underscores, and hyphens. Base URLs accept HTTP or HTTPS and an optional port and path. Credentials, queries, fragments, and ambiguous base paths are rejected during app construction. `{}` disables upstream routing. Decoded proxy paths reject dot segments, backslashes, percent signs, semicolons, control characters, and a leading slash within the forwarded suffix. Clients may receive upstream redirects. GateForge itself only connects to configured destinations and ignores ambient HTTP proxy variables.

The shared client pools connections and relays caller cookies and upstream `Set-Cookie` headers without storing upstream cookies between requests. GateForge strips `Forwarded`, `X-Forwarded-*`, `X-Real-IP`, and common URL rewrite headers supplied by clients. Upstream services should apply their own authorization and trust policies to forwarded application headers.

## Limits and failure responses

Each worker admits up to 16 concurrent proxy requests, including response delivery. It buffers up to 2 MiB per inbound body and 4 MiB per upstream body, measured in transmitted bytes. Body upload has a 10-second deadline and the upstream exchange has a 15-second deadline. HTTPX also applies separate connect (3 s), read and write (10 s each), and pool wait (2 s) timeouts.

| Status | Gateway condition |
| --- | --- |
| `400` | Invalid proxy path or query, or a disconnect during upload |
| `404` | Unknown service |
| `405` | Unsupported method on a proxy route |
| `408` | Request body deadline exceeded |
| `413` | Request body exceeds 2 MiB |
| `502` | Upstream connection, protocol, or read failure, or response too large |
| `503` | Worker or connection pool is at capacity |
| `504` | Upstream deadline or HTTPX network timeout |

Authentication, per-caller rate limits, ingress connection controls, and deployment review are future work. Buffered proxying is intended for bounded HTTP messages. Streaming and protocol upgrades are outside Phase 1.

## Development

```bash
python -m unittest discover -s tests -v
```

The suite includes in-process ASGI tests and a live loopback HTTP test. GitHub Actions runs it on Python 3.11 and 3.12. See the [roadmap](docs/ROADMAP.md), [Phase 1 implementation notes](docs/learning/phase-01.md), and [changelog](CHANGELOG.md).
