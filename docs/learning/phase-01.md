# Phase 1 · Bounded HTTP reverse proxy

GateForge exposes a service-name based reverse proxy. The caller chooses a configured service, a path suffix, an HTTP method, and an application payload. The operator chooses the upstream scheme, host, port, and base path. This makes the gateway useful for controlled routing to services that can include private network addresses.

## Request flow and key functions

| Code | Responsibility |
| --- | --- |
| [`load_routes()` and `parse_upstream()`](../../gateforge/config.py) | Load the environment or an explicit test mapping, validate it at app construction, and store parsed `httpx.URL` values. Validate the original base path before HTTPX can normalize it. |
| [`create_app()`](../../gateforge/main.py) | Register liveness and proxy routes. Own the HTTPX client and admission semaphore through the FastAPI lifespan. Assign each proxy method a unique OpenAPI operation. |
| [`ProxyRoute.handle()`](../../gateforge/access.py) | Reject unsupported methods with a complete `Allow` header and enforce the per-worker concurrency ceiling through downstream response delivery. [Phase 2](phase-02.md) moved it from `proxy.py` and added access checks. |
| [`forward()` and `read_body()`](../../gateforge/proxy.py) | Select the validated destination, validate and encode the suffix, preserve query bytes, read the limited body, and translate transport failures into gateway status codes. |
| [`filter_headers()` and `request_headers()`](../../gateforge/proxy.py) | Drop hop-by-hop and `Connection`-nominated fields. Use a raw list to preserve duplicate end-to-end fields. Remove incoming forwarding and host metadata at the trust boundary. |
| [`relay_response()`](../../gateforge/proxy.py) | Read bounded wire bytes, regenerate framing, preserve valid representation lengths for `HEAD` and `304`, and return the upstream status. |

## Design decisions and trade-offs

### Destination and trust boundary

`forward()` changes only the path and query fields of the stored URL. Joining paths as URL components prevents the request from changing the authority. The configured base can include a prefix such as `/v1`. The gateway rejects decoded dot segments, backslashes, semicolons, and percent signs because servers can interpret these differently when normalizing paths. Some legitimate upstream URL syntaxes are therefore unavailable through this baseline.

The HTTP client disables redirects and ambient proxy settings. Upstream `Location` still reaches the caller. The route table is a configuration boundary and assumes trusted operators, DNS, and upstream behavior. Authorization is still required for real service exposure. An allowed service can implement its own outbound requests or interpret application-specific headers and query parameters, so service authorization and network egress controls have separate roles.

### Async lifecycle, pooling, and session isolation

Uvicorn delivers ASGI messages. Request reads, socket I/O, and response sends can yield to other tasks on the worker event loop. FastAPI's lifespan owns one HTTPX client per worker, allowing keep-alive reuse and closing idle connections at shutdown. Each upstream response has its own stream context. A successful read can return the connection to the pool. Rejected, cancelled, and failed reads close the stream so an unusable connection cannot occupy the pool indefinitely.

HTTPX clients support cookie persistence by default. A process-wide cookie jar could replay an upstream session value on a different caller's request. GateForge installs a standard-library cookie policy that declines storage for every domain. It still relays inbound `Cookie` and duplicate upstream `Set-Cookie` fields. The TCP connection is shared infrastructure, and session headers remain per request. [HTTPX client documentation](https://www.python-httpx.org/advanced/clients/)

### HTTP relay semantics

An intermediary removes hop-by-hop fields and also parses every `Connection` value for extra header names to strip. A raw header list preserves independent `Set-Cookie` values. HTTPX derives the upstream `Host` and frames the buffered request. GateForge appends its own `Via` entry to forwarded requests and frames the downstream body using the bytes it actually sends. `HEAD` and `304` can carry the length of the corresponding representation while sending no body. GateForge requests identity encoding and can relay compressed upstream bytes with their original `Content-Encoding` if the origin compresses anyway. [RFC 9110 on connection fields](https://www.rfc-editor.org/rfc/rfc9110.html#section-7.6.1), [RFC 9110 on Via](https://www.rfc-editor.org/rfc/rfc9110.html#section-7.6.3), [RFC 9110 on Content-Length](https://www.rfc-editor.org/rfc/rfc9110.html#section-8.6)

### Deadlines, backpressure, and errors

HTTPX connect, read, write, and pool timeouts limit specific phases of socket work. A separate total upstream deadline also catches a response that keeps making small amounts of progress. Request-body reading has its own deadline. Gateway overload returns `503`, upstream timeouts return `504`, and upstream I/O failures return `502`. Upstream application status codes pass through. The gateway makes one attempt, since timing out while waiting for a response does not reveal whether the upstream already performed a write. [HTTPX timeout documentation](https://www.python-httpx.org/advanced/timeouts/)

Buffering lets the gateway enforce complete-body limits and return a coherent error before sending downstream headers. It adds memory copies and delays the first byte. A declared oversize body can be rejected without reading it, and every chunk still counts toward the limit. The semaphore bounds concurrent buffering and stays held through the ASGI send. It is per worker and shared across all callers. Connections waiting for HTTP headers and slow downstream readers still need limits at the ingress layer. Per-caller fairness belongs to Phase 2.

## Verification

- Configuration tests cover precedence, defaults, malformed input, and fail-fast URL validation.
- In-process ASGI tests use a mock upstream transport to cover successful forwarding, HTTP semantics, cookie isolation, header filtering, limits, timeout mapping, stream cleanup, and admission control.
- The live HTTP test starts two Uvicorn listeners on loopback. It verifies sample forwarding, confirms reuse by comparing the upstream peer socket address across sequential requests, and checks that shutdown closes the HTTPX client.
- `python -m unittest discover -s tests -v` runs these checks locally and in the CI matrix. Docker Compose provides the local two-service smoke test described in the README.

## Interview questions

1. What does the operator-controlled URL map protect, and what still belongs to DNS, egress, and upstream authorization?
2. How can sharing an HTTP client leak cookies, and how can the gateway pool connections while keeping headers isolated by request?
3. Why do `Connection` values affect filtering, and why is a dictionary lossy for HTTP headers?
4. How can a response satisfy the HTTPX read timeout and still exceed the total deadline?
5. What can `Content-Length` mean on a `HEAD` or `304` response, and when should the gateway compute its own?
6. When would you replace buffering with streaming, and how would that change error handling after response headers have been sent?
7. Why is process-local concurrency control useful alongside a per-caller token bucket? What breaks when either policy is expected to work across replicas?
