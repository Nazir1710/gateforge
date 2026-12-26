# Phase 6 · A dashboard for an API gateway

Phase 6 puts a face on the gateway without changing it. The [dashboard guide](../../frontend/README.md) covers setup; this note explains the decisions.

## Single-page application and the same-origin policy

The dashboard is static files. The browser downloads them once and then calls the gateway with `fetch`. An **origin** is scheme, host and port, and a browser stops a page from reading replies from another origin unless that server opts in with **CORS** headers.

Two ways to connect a dashboard:

| Approach | Gateway change | Trade-off |
| --- | --- | --- |
| **Same origin** (chosen): a forwarder serves both | None | Needs a forwarder; live mode cannot point at an arbitrary gateway |
| CORS on the gateway | Allow-list, preflight handling | Flexible, and one more security setting to get wrong |

CORS is not authentication. It restricts what *other web pages* can read; `curl` ignores it. The keys do the protecting.

A finding from testing: the Vite servers enable CORS for other `localhost` ports by default, which would have let a page from another local app read proxied replies. It is switched off, and a test asserts it.

## Credentials in a browser

| Storage | Survives reload | Readable by injected script |
| --- | --- | --- |
| **Memory** (chosen) | No | Only by code that can reach the app's internals |
| `sessionStorage` | Yes, this tab | Yes, trivially |
| `localStorage` | Yes, always | Yes, and it lingers on disk |
| `HttpOnly` cookie | Yes | No, but needs a session endpoint and CSRF defences |

Retyping after a reload is the price of not leaving an administrator key behind. A real multi-user console would use per-user login and short-lived sessions, which the gateway does not have.

Anything in a `VITE_` variable is compiled into the public JavaScript. There is no such thing as a secret in a front-end build.

## Defence in depth

- The **gateway** authorizes every call. Nothing in the browser is a security boundary.
- A **Content-Security-Policy** limits where scripts load from and where the page may connect. The sample build uses `connect-src 'none'`.
- A `<meta>` policy cannot forbid framing, so the host sends `frame-ancestors 'none'` to stop clickjacking a "Clear cache" button.
- A shared origin requires containment for direct upstream navigation. The release review added a response sandbox, forced downloads, and removal of browser-control headers to both Vite forwarders. The live hosting example applies the same controls.
- `redirect: "manual"` keeps the key from following an upstream redirect.

## Two browser surprises

**`cache: "no-store"` changes the request.** To skip the browser's own cache, the playground asks for `no-store`, and the Fetch standard then adds `Cache-Control: no-cache` and `Pragma: no-cache`. The gateway honours those, so every read would have bypassed its cache and the demonstration would never show `HIT`. Setting both headers explicitly, to values that change nothing (`max-age=86400`), keeps the browser from adding its own.

**A dead gateway looks alive.** Behind a forwarder, an unreachable gateway is an ordinary `502` or `500` response, not a network error. Showing it as "the gateway answered 500" would be false. GateForge stamps `X-Request-ID` on its replies, so a 5xx without one is attributed to the path in between.

## Metrics on the client

The JSON analytics have no latency, but `/metrics` has a histogram. A Prometheus bucket counts observations **at or below** a bound, so buckets are cumulative. To estimate a percentile:

1. Find the bucket containing rank `q × total`.
2. Interpolate linearly between its bounds.
3. Above the last finite bound, only say "more than".

The answer is only as fine as the buckets. A P95 of "17 ms" means "somewhere in the 10–25 ms bucket".

**Counters are not rates.** The gateway reports totals since start. The dashboard subtracts successive readings to draw requests per refresh, and starts over when uptime goes backwards, which means a restart. It sees only the time the tab was watching, which is what Prometheus exists to solve.

## Honest sample data

A demo that looks live is a false claim about a system. Here the pages depend on a `GatewaySource` interface with two implementations, so sample mode cannot reach the network by accident, a banner stays on every page, every simulated reply says so, and the sample-only build does not contain the live client. The simulator is an imitation for illustration: it proves nothing about the gateway.

## Testing

| Layer | Catches | Misses |
| --- | --- | --- |
| Types and lint | Shape mistakes, hook misuse | Anything about runtime data |
| Unit tests | Parsing, validation, error mapping, simulator | Browser behaviour |
| Browser test against a real gateway | Contract drift, headers, caching, layout overflow | Judgement |
| Looking at screenshots | A stale "Ready" under an error banner, clipped text | Regressions next week |

Types alone cannot keep a client honest about a server. The release review added runtime validation and checks of each model's field names, types, enum values, and required fields against the gateway's OpenAPI schema.

## Walkthrough

1. [`api/types.ts`](../../frontend/src/api/types.ts) and [`api/client.ts`](../../frontend/src/api/client.ts): models and safe requests.
2. [`api/live.ts`](../../frontend/src/api/live.ts) and [`demo/source.ts`](../../frontend/src/demo/source.ts): the two sources.
3. [`state/DashboardProvider.tsx`](../../frontend/src/state/DashboardProvider.tsx): polling, stale-data rules, derived traffic.
4. [`api/prometheus.ts`](../../frontend/src/api/prometheus.ts): exposition parsing and quantiles.
5. [`lib/validate.ts`](../../frontend/src/lib/validate.ts): why the playground cannot leave `/proxy`.
6. [`e2e/run.mjs`](../../frontend/e2e/run.mjs): the behaviour in one script.

## Interview questions

### Basic

1. **What is an origin?** Scheme, host and port together.
2. **Can a front-end build keep a secret?** No. Everything shipped to the browser is readable.
3. **Why show loading, empty and error states separately?** They mean different things and call for different actions.
4. **Is hiding an admin button enough?** No. The server must refuse the call.

### Intermediate

5. **What does CORS protect against, and what not?** Other pages reading replies in a user's browser; not direct requests.
6. **Why keep a token in memory and not `localStorage`?** Less persistence and easier containment, at the cost of retyping.
7. **Why stop polling after a `401`?** Retrying a refused key only creates failures and noise.
8. **How do you stop a slow response from overwriting newer state?** Abort the old request, and tag data with the source it came from.

### Advanced

9. **Why can a percentile from a histogram be wrong?** Interpolation assumes an even spread inside the bucket.
10. **Why can percentiles not be averaged across workers?** Aggregate the bucket counts first, then estimate.
11. **A dashboard shares an origin with proxied content. What is the risk?** Upstream script could act as the dashboard; sandbox or separate the origin.
12. **How would you add real user accounts?** A login endpoint, short-lived sessions in `HttpOnly` cookies, CSRF protection and roles. It is backend work, not a front-end feature.
