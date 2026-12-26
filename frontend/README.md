# GateForge dashboard

A demonstration and management interface for the GateForge API gateway. The gateway is the product; this shows what it does.

![Overview page in live mode](../docs/screenshots/overview.png)

React, TypeScript, Vite, Tailwind CSS, Recharts and Lucide. It talks only to endpoints the gateway already has.

## Pages

| Page | Shows | Live source |
| --- | --- | --- |
| Overview | Readiness, uptime, requests, errors, latency, cache hit ratio, service health | `/admin/analytics/overview`, `/admin/analytics/services`, `/metrics` |
| Services | Strategy, instances and totals for each service | `/admin/analytics/services`, `/metrics` |
| Upstream health | Health, circuit state, routability, probes, circuit changes, failover | `/admin/analytics/services`, `/metrics` |
| API playground | Requests to configured services, with status, latency, headers and body | `/proxy/{service}/{path}` |
| Rate limiting | Decisions, your remaining quota, a burst that reaches `429` | `/admin/analytics/*`, `/proxy/…` |
| Cache | Hits, misses, per-service counters, invalidation with confirmation | `/admin/analytics/services`, `DELETE /admin/cache/{service}` |
| Monitoring and docs | Request flow, Prometheus and Grafana, Swagger link, setup | static |

Without any key, live mode reads only the public `/health`.

## Live and sample data

| | Live | Sample data |
| --- | --- | --- |
| Figures | Read from the gateway behind the dashboard | Invented, in [`src/demo/source.ts`](src/demo/source.ts) |
| Playground, `429` burst, invalidation | Real requests with your keys | Simulated in the browser; nothing is sent |
| Keys | Entered by you | None |
| Marking | Footer names the worker reading | Banner on every page, "Simulated response" on every reply |

The sample imitates a token bucket (10 tokens, 1 per second) and a 30-second cache for three made-up services. It accepts only `GET` and `POST`. It is an illustration, not the gateway's code, and none of its numbers are measurements.

Two things live mode derives rather than reads:

- **Latency percentiles** are estimated in the browser from the gateway's histogram buckets, with the same interpolation Prometheus uses.
- **Requests per refresh** is the difference between successive readings in the open tab. The gateway keeps no history.

All statistics belong to **one worker**: the one that answered.

## Point live mode at one worker

**Live mode needs a gateway that is a single worker process.** Each reading is three requests (overview, services, metrics), and the gateway keeps statistics per process. Behind `uvicorn --workers N` or a load balancer over replicas, the three can come from different processes and successive readings jump between them: with two workers, repeated reads of one service returned 10 and then 2 completed requests. Totals, the per-refresh chart and the health view then mean nothing.

Run one Uvicorn worker (the default) and point `GATEFORGE_URL` or your reverse proxy at that process. To watch several replicas, scrape each one with Prometheus. Invalidation from the dashboard also reaches only the answering worker with the in-memory cache.

## Run locally

Needs Node 22.18+ within the 22 line or Node 24, and a running gateway. CI and the release browser checks use the exact Node version in `frontend/.nvmrc`.

```bash
# In the repository root: start the gateway and sample upstreams.
cp .env.example .env
docker compose build
docker compose run --rm --no-deps gateway python -m gateforge.keygen \
  --client ops --admin --service demo --service catalog --service resilient
# Put the printed "record" into GATEFORGE_API_KEYS in .env as a JSON array. Keep "api_key".
docker compose up --wait

cd frontend
nvm use                 # if you use nvm
npm ci
npm run dev
```

Open the printed address, choose **Keys**, and paste the `api_key`. One key with `--admin` and services works for both fields. A separate proxy key without `--admin` is closer to real use.

Live-mode dev and preview forward `/health`, `/proxy`, `/admin`, `/metrics`, `/docs` and `/openapi.json` to `http://127.0.0.1:8000`. Point them at another trusted gateway with `GATEFORGE_URL`. Node reads this variable without passing it to the browser. The `demo` Vite mode disables forwarding.

## Security

- **No key is built in.** There is no `VITE_` variable for one, and nothing to configure that would put one in the bundle.
- **Keys stay in memory.** They are not written to storage, cookies or URLs, and a reload forgets them. A browser password manager may still offer to save them; decline.
- **Same origin only.** Requests use relative paths, so there is no gateway address to mistype, and the gateway needs no CORS. The forwarding servers have CORS disabled.
- **No cookies, no redirects.** Requests omit credentials, and an upstream redirect is reported without being followed, so a key cannot be carried elsewhere.
- **The gateway decides.** Hiding a button protects nothing. Every admin call is authorized by the gateway, and a refused key is not retried.
- **No arbitrary destinations.** The playground builds `/proxy/{service}/{path}` and rejects anything that would escape it.
- **Upstream content is shown as text.** Built pages also carry a Content-Security-Policy that allows scripts and connections from their own origin only.
- **Upstream addresses never reach the browser.** The gateway reports instances as `backend-1`, `backend-2`.

Both Vite servers force `/proxy` responses to downloads on direct navigation and apply a restrictive response-level CSP with `sandbox` and `nosniff`. They remove browser-control headers such as `Set-Cookie`, `Clear-Site-Data`, `Location`, `Refresh` and CORS grants. The playground can still read response bytes and displays a bounded text preview. Treat Swagger UI as a trusted administrative tool since its normal asset loading is outside the upstream response policy.

## Checks

```bash
npm run lint
npm run typecheck
npm test                 # unit tests: parsing, validation, API errors, sample mode
npm run build            # live and sample modes, in dist/
npm run build:demo       # sample mode only, in dist-demo/
npm run e2e              # needs both builds, Google Chrome, and GateForge installed in ../.venv
npm run build:pages      # offline demo with absolute /gateforge/ asset paths
npm run e2e:demo         # checks the offline build in Chrome without a gateway
```

`npm run e2e` starts sample upstreams, a gateway, Vite dev and preview on free loopback ports. Chrome verifies direct navigation containment, the offline build's network behavior, and live flows. The test checks OpenAPI field types and required fields and writes screenshots to `e2e/output/`.

If an install fails, check `node --version` and `npm --version` before changing the lockfile. The prior Node 25 failure logged missing optional WASI packages and that runtime is outside the supported toolchain. Retry with the pinned Node version and `npm ci` in a fresh checkout. Preserve the npm debug log and error code if it recurs on the supported version.

## Free static hosting (sample data only)

```bash
npm ci && npm run build:demo
```

Upload `dist-demo/` to GitHub Pages, Cloudflare Pages, Netlify or any static host. Asset paths are relative and routes use `#/`, so a sub-path needs no configuration or rewrite rules. On hosts that build for you, use `frontend` as the base directory, `npm run build:demo` as the command and `dist-demo` as the output.

For GateForge’s GitHub project site, the manual Pages workflow builds with `npm run build:pages`, verifies the artifact under `/gateforge/`, and uploads `dist-demo/`. [Publication checklist](../docs/RELEASE.md)

Publish `dist-demo/` for public use. The build rejects retained live-client code, has no key fields and uses `connect-src 'none'`. To preview it locally, use `npm run preview -- --mode demo --outDir dist-demo`.

## Self-hosting live mode

Serve `dist/` and the gateway from one origin, with `proxy_pass` pointing at [one gateway worker](#point-live-mode-at-one-worker), not a balanced pool. This nginx server block keeps administration private:

```nginx
server {
    listen 127.0.0.1:8080;
    root /srv/gateforge-dashboard;   # the contents of frontend/dist
    client_max_body_size 2m;
    access_log off;
    add_header Content-Security-Policy "frame-ancestors 'none'" always;
    add_header X-Content-Type-Options nosniff always;

    location / { try_files $uri $uri/ =404; }

    location = /health { proxy_pass http://127.0.0.1:8000; }
    location /proxy/ {
        proxy_hide_header Content-Disposition;
        proxy_hide_header Content-Security-Policy;
        proxy_hide_header Content-Security-Policy-Report-Only;
        proxy_hide_header Cache-Control;
        proxy_hide_header Set-Cookie;
        proxy_hide_header Set-Cookie2;
        proxy_hide_header Clear-Site-Data;
        proxy_hide_header Location;
        proxy_hide_header Refresh;
        proxy_hide_header Link;
        proxy_hide_header Alt-Svc;
        proxy_hide_header NEL;
        proxy_hide_header Report-To;
        proxy_hide_header Reporting-Endpoints;
        proxy_hide_header Service-Worker-Allowed;
        proxy_hide_header Access-Control-Allow-Origin;
        proxy_hide_header Access-Control-Allow-Credentials;
        proxy_hide_header Access-Control-Allow-Headers;
        proxy_hide_header Access-Control-Allow-Methods;
        add_header Content-Disposition attachment always;
        add_header Content-Security-Policy "sandbox; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'" always;
        add_header X-Content-Type-Options nosniff always;
        add_header X-Frame-Options DENY always;
        add_header Cache-Control no-store always;
        add_header Cross-Origin-Resource-Policy same-origin always;
        add_header Referrer-Policy no-referrer always;
        proxy_pass http://127.0.0.1:8000;
    }

    # Administration, metrics and API docs stay private. Widen only to networks you trust.
    location /admin/         { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8000; }
    location = /metrics      { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8000; }
    location = /docs         { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8000; }
    location = /openapi.json { allow 127.0.0.1; deny all; proxy_pass http://127.0.0.1:8000; }
}
```

Use the gateway directly from API clients when redirects, cookies or embeddable media need to retain their upstream semantics. Keep the dashboard on a private origin and serve third-party or user-generated documents from a separate origin. The example listens on loopback. Wider access requires TLS, ingress limits and an operator review.

## Limitations

- One worker's view, current totals only, and [only a single-worker gateway gives coherent readings](#point-live-mode-at-one-worker). Use Prometheus and Grafana for history, rates, alerts and more than one replica.
- The gateway does not report its configured quota, rate limit backend, cache TTL or scope, weights, or whether a service has a health check, so the dashboard does not show them.
- Remaining quota is known only from replies to requests sent from this tab.
- Live mode must share the gateway's origin and be served from its root.
- Browsers set some headers themselves, so the playground cannot send arbitrary ones such as `Cookie` or `Host`. It also forwards the browser's own `User-Agent` and `Accept` headers, which become part of cache keys.
- Tested in Chrome. Firefox and Safari have not been checked.
