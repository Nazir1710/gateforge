# GateForge

A Python API gateway designed to learn and demonstrate backend infrastructure engineering.

**Status:** v0.1.0 development scaffold. Not a production-ready public proxy.

## Implemented

- Configured upstream routing over HTTP(S)
- Shared asynchronous HTTP client and connection pooling
- Request/query forwarding, hop-by-hop header filtering
- Bounded request and response bodies, upstream timeout/error mapping
- Health endpoint and OpenAPI documentation
- Eight automated tests

## Quick start

Python 3.11+ required.

```bash
python -m venv .venv
source .venv/bin/activate
pip install -e .
# Terminal 1
uvicorn examples.upstream:app --port 8001
# Terminal 2 (activate the virtual environment there too)
uvicorn gateforge.main:app --port 8000
# Terminal 3
curl 'http://127.0.0.1:8000/proxy/demo/echo?message=hello'
```

Open http://127.0.0.1:8000/docs for the OpenAPI interface.

Configure upstreams with a trusted operator-controlled JSON environment variable:
```bash
export GATEFORGE_UPSTREAMS='{"demo":"http://127.0.0.1:8001"}'
```

Run tests: `python -m unittest discover -s tests -v`.

Docker: `docker compose up --build` (includes a local sample service).

## Architecture

Client → FastAPI routing → configured upstream → HTTPX pooled client → response.

This version buffers bounded HTTP messages; streaming, WebSockets, multi-tenant authentication, distributed rate limiting, caching, load balancing and metrics are future work. The upstream allowlist must be controlled by a trusted operator. Do not expose arbitrary route creation or deploy the gateway openly until authenticated routing and a security review are complete. No production throughput claims are made.

## Development roadmap

See [docs/ROADMAP.md](docs/ROADMAP.md). Collaboration instructions are in AGENTS.md and CLAUDE.md.
