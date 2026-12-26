# Phase 3 · Load balancing, health checks, and safe failover

## Scaling and the reverse proxy

Vertical scaling gives one process or machine more CPU, memory, or network capacity. Horizontal scaling adds instances and distributes traffic among them. Adding workers can raise capacity for independent requests, but shared state, database contention, and uneven request costs still matter. Scaling the gateway and scaling a service behind it are separate operations. Redis shares quota state across gateway replicas. The routing state and connection pools are local to each worker.

A reverse proxy accepts a request for a service and forwards it to an origin. Load balancing adds a choice among instances of that service. In GateForge, a caller requests `/proxy/demo/echo`. The API key grants access to `demo`, quota is charged for `demo`, and only then does the gateway choose an instance from an operator-configured pool. Instances in a pool should implement the same contract.

## Selection algorithms

| Strategy | Operation | Good fit and trade-off |
| --- | --- | --- |
| Round robin | Advance a cursor through the configured order, skipping excluded or unhealthy instances. | Simple for similar instances and request costs. Equal request counts can still produce unequal work. |
| Smooth weighted round robin | Add each eligible instance's weight to its running score. Pick the highest score and subtract the total eligible weight from that instance. | Distributes more work to larger instances while spreading their turns through the sequence. Weights are configured estimates and do not react to load. |
| Least active requests | Choose the instance with the fewest active upstream exchanges and rotate ties. | Reacts to long requests visible to this worker. It has no view of another worker, queueing inside a backend, or relative CPU costs. |

For weights `5, 2, 1`, the deterministic healthy sequence with configured-order ties is `A B A A C A B A`. A backend's score is reset when selection sees that its health generation changed. After a successful failover request two selection decisions have taken place, so simple traffic ratios describe attempts when the set and weights are stable.

### Concurrency and request tracking

An event loop can switch between tasks at an `await`. If selection looked at active counts, performed I/O, and only then incremented the count, parallel tasks could repeatedly choose the same idle backend. `BackendPool.lease()` makes selection and the increment one synchronous operation on a worker. The lease subtracts from the active count in `finally`, including on a timeout or cancellation. The active count covers the upstream exchange. The separate gateway admission slot covers downstream delivery as well.

The shared foreground HTTPX pool owns origin connections. Per-instance counters track attempts and active upstream exchanges. Multiple sequential requests can reuse one connection, which the integration test checks from the origin's side. An earlier version also counted TCP opens through HTTPX's trace callback; nothing read those counters, so they were removed. [HTTPX trace extension](https://www.python-httpx.org/advanced/extensions/#trace)

## Health and recovery

Active checks send a private `GET` to each configured health endpoint. They accept `2xx`, use a separate HTTP client and bounded probe concurrency, and close responses after reading the status. The per-probe deadline includes connection establishment and cleanup. The probe loop sleeps for the configured interval after an exchange. Shutdown cancels and joins every probe before closing its client.

Passive checks use foreground transport errors and upstream `502`, `503`, and `504` as failure signals. Local pool exhaustion and expiry of the shared request deadline do not supply instance health evidence. Successful traffic or probes reset a healthy instance's failure streak. After the failure threshold, selection excludes that instance. After the recovery threshold of successful probes, selection includes it again. A generation counter rejects observations started before a state transition, so a slow request cannot accidentally undo a newer state.

Instances start eligible while initial probes run. A worker can briefly disagree with another worker based on timing or network locality. Tighter intervals detect failures sooner and increase probe traffic. Higher thresholds dampen flapping and delay both exclusion and restoration. Legacy URL routes retain foreground behavior without probes. The public `/health` answers only for gateway liveness, so a healthy gateway can return `503` for an unavailable service.

## Failover, idempotency, and retry amplification

An operation is safe when its defined semantics are read-only. An operation is idempotent when repeating it has the same intended effect as executing it once. `PUT` and `DELETE` can be idempotent and can still change state. GateForge retries only empty-body `GET`, `HEAD`, and `OPTIONS` after a connection error or connection timeout before the response stream is established. This relies on HTTPX classifying connection establishment separately from reads and writes. A response timeout after sending a request is ambiguous because the origin might already have acted. An HTTP `503` may contribute to excluding a backend, and the current request receives that response. [RFC 9110 on safe and idempotent methods](https://www.rfc-editor.org/rfc/rfc9110.html#section-9.2), [HTTPX transport documentation](https://www.python-httpx.org/advanced/transports/)

One incoming request may select one different healthy alternate. Both attempts use the original 15-second upstream deadline and share the original admission slot. Authorization and token consumption occur before this loop, so retries do not consume additional caller quota. If an attempted exchange fails and there is no alternate, the gateway maps that connection error or timeout. When a request finds an empty healthy set, it returns `503`.

Retry amplification occurs when clients, gateways, and downstream services independently repeat the same work. If three layers each make up to two attempts, one original call can become eight calls at the last layer. Failing backends can also push too much traffic onto survivors and create a cascading failure. The single alternate, narrow error classification, shared deadline, bounded admission, and health exclusion limit the gateway's contribution. No fleet-wide retry budget is implemented.

## Implementation walkthrough

1. [`load_routes()` and `parse_service()`](../../gateforge/config.py) normalize URL-string routes and explicit pools into validated service definitions. Instance URLs and probe paths are set by the operator.
2. [`create_app()`](../../gateforge/main.py) owns the store, HTTP clients, and probe task group through FastAPI's lifespan. Each worker builds its own backend state.
3. [`ProxyRoute.handle()`](../../gateforge/access.py) retains the Phase 2 order of authentication, authorization, admission, and atomic quota consumption.
4. [`BackendPool.lease()` and `Backend.observe()`](../../gateforge/balancing.py) coordinate candidate selection, active request accounting, and current health state.
5. [`probe_backend()`](../../gateforge/health.py) bounds background I/O and records health. [`forward()` and `relay_response()`](../../gateforge/proxy.py) handle foreground I/O, bounded failover, and HTTP framing. The downstream HTTP server provides `Date` and `Server`, while the relay preserves repeated end-to-end fields such as `Set-Cookie`.
6. [`CONSUME_SCRIPT`](../../gateforge/redis_store.py) still serializes client and service buckets. The Phase 2 audit added write-permission checks before updates and preserved TTLs through backward clock steps. See [Phase 2](phase-02.md) for the token-bucket design. [Redis scripting](https://redis.io/docs/latest/develop/programmability/eval-intro/), [Redis Lua ACL preflight](https://redis.io/docs/latest/develop/programmability/lua-api/#redisacl_check_cmdcommand-arg)

The strategy tests check ratios, order, health transitions, and active counts under concurrency. The HTTP tests run two real origins, stop and restart one, and verify socket reuse and response headers. The Compose smoke test verifies both demo instances and a shared Redis quota across two gateway containers. GateForge still buffers bounded bodies and uses static service configuration. Health decisions and counts reset with each worker.

## Interview questions

| Level | Question | Topics to cover |
| --- | --- | --- |
| Basic | What changes when you scale horizontally? | More instances, request distribution, shared state, and downstream capacity. |
| Basic | What does a reverse proxy do before it can load balance? | Accept the service request, apply policy, and build a request for an operator-selected origin. |
| Basic | How do passive and active health checks differ? | Real traffic versus scheduled probes, complementary signals, and recovery. |
| Intermediate | Why can equal request counts produce unequal loads? | Request duration, instance capacity, and long-running exchanges. |
| Intermediate | When is least active more useful than round robin? | Variable service times, a reasonable local estimate of concurrent load, and rotating ties. |
| Intermediate | Can the gateway retry an idempotent `PUT` after a read timeout? | The operation may already have executed. GateForge permits only its narrower safe-method policy. |
| Advanced | Where is the race in least-active selection? | Selecting and incrementing across a yield. A synchronous lease avoids that interleaving within one worker. |
| Advanced | How can a delayed success affect health after a failure? | It can describe an older state. A generation check discards it before applying thresholds. |
| Advanced | How would you diagnose a retry storm across several tiers? | Trace attempts per incoming request, remaining deadlines, survivor load, and retries at each tier. |
| Advanced | Which state should live in Redis, and which state should stay local? | Global quota correctness benefits from shared state. Local health has useful network perspective and avoids a new dependency in backend selection. |
