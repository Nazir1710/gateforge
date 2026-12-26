# Manual acceptance testing

The local lab runs two GateForge workers as separate gateway containers, two identifiable origins, separate quota and cache Redis servers, the live dashboard, an offline dashboard, Prometheus and Grafana. The override adds dedicated services for exercising policies independently. All published ports bind to IPv4 loopback.

## Start the lab

From the repository root, use Python 3.11+, Docker Compose 2.24.4+ and the Node version in `frontend/.nvmrc`. Check free disk with `df -h .` before building. Use Bash or Zsh for the examples.

```bash
python -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m examples.manual_credentials
(cd frontend && nvm use && npm ci && npm run build && npm run build:demo)

lab() {
  if [ -n "${GATEFORGE_COMPOSE_BIN:-}" ]; then
    "$GATEFORGE_COMPOSE_BIN" --env-file .manual-testing/compose.env -p gateforge-manual \
      -f compose.yaml -f compose.manual.yaml --profile monitoring "$@"
  else
    docker compose --env-file .manual-testing/compose.env -p gateforge-manual \
      -f compose.yaml -f compose.manual.yaml --profile monitoring "$@"
  fi
}
lab up -d --build --wait --wait-timeout 90
lab ps
```

The optional `GATEFORGE_COMPOSE_BIN` points to a standalone Compose v2 executable. Skip credential generation when reusing an existing lab. API keys expire after 24 hours. To create a fresh lab after expiry, run `lab down`, move `.manual-testing` to a private backup path outside the repository, regenerate it, and restart. Grafana retains its first password in its named volume. To reset it with new lab credentials, run `lab down --volumes` before regenerating. This also removes the lab's Prometheus history. Skip the volume reset if you want to keep those records and the existing Grafana password.

## URLs and access

| Component | Address |
| --- | --- |
| Gateway | [http://127.0.0.1:8000](http://127.0.0.1:8000/health) |
| Gateway peer | [http://127.0.0.1:8002](http://127.0.0.1:8002/health) |
| Swagger UI / OpenAPI | [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs) / [JSON](http://127.0.0.1:8000/openapi.json) |
| Upstream a | [http://127.0.0.1:8101/health](http://127.0.0.1:8101/health) |
| Upstream b | [http://127.0.0.1:8102/health](http://127.0.0.1:8102/health) |
| Live dashboard | [http://127.0.0.1:4173](http://127.0.0.1:4173/) |
| Offline dashboard | [http://127.0.0.1:4174](http://127.0.0.1:4174/) |
| Prometheus | [http://127.0.0.1:9090](http://127.0.0.1:9090/) · [Targets](http://127.0.0.1:9090/targets) |
| Grafana | [http://127.0.0.1:3000](http://127.0.0.1:3000/) · [GateForge Overview](http://127.0.0.1:3000/d/gateforge-overview/gateforge-overview) |
| Quota Redis / cache Redis | `redis://redis:6379/0` / `redis://cache-redis:6379/0` inside Compose |

Load credentials from the gitignored file in each testing shell. Print only the values you need to paste, and keep them out of screenshots and shared terminal output.

```bash
source .manual-testing/access.sh
API=http://127.0.0.1:8000
PEER=http://127.0.0.1:8002
printf 'Admin key: %s\nProxy key: %s\n' "$ADMIN_KEY" "$DEMO_KEY"
```

In the live dashboard, switch to **Live**, choose **Keys**, and paste `ADMIN_KEY` into the admin field and `DEMO_KEY` into the proxy field. The key store is in memory. Load them again after a reload. The offline dashboard uses sample data immediately. Sign in to Grafana as `admin` with the password in `GRAFANA_PASSWORD`, then open **Dashboards → GateForge Overview**. In Swagger UI use **Authorize** with the corresponding caller or admin key.

## Run the checks

Commands assume both upstreams are running unless instructed otherwise. The gateway's liveness stays up when origins fail. Internal Redis is reachable through Compose, for example `lab exec -T redis redis-cli PING` and `lab exec -T cache-redis redis-cli PING` each return `PONG`.

### 1. Forwarding and credentials

```bash
curl -si "$API/proxy/demo/echo"
curl -si -H "X-API-Key: $LIMITED_KEY" "$API/proxy/weighted/echo"
curl -si -H "X-API-Key: $LIMITED_KEY" "$API/admin/analytics/overview"
curl -si -H "X-API-Key: $LIMITED_KEY" -X POST --data 'example body' \
  "$API/proxy/demo/echo?item=1&item=2"
```

Expect `401`, `403`, `403`, then `200` with `{"method":"POST","query":[["item","1"],["item","2"]],"body":"example body"}`. The response identifies the origin in `X-Demo-Instance` and carries a gateway `X-Request-ID`. Repeat the authorized request with a deliberately incorrect key to see `401`.

### 2. Distributed quotas

Run these four requests in quick succession after leaving the `burst` bucket idle for at least 15 seconds.

```bash
for host in "$API" "$PEER" "$API" "$PEER"; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$host/proxy/burst/echo" |
    grep -Ei '^HTTP|^x-ratelimit-|^retry-after:'
done
```

The service bucket has three tokens and refills one every five seconds. Expect `200, 200, 200, 429`, decreasing remaining quota and a `Retry-After` on rejection. This uses one key across two gateways backed by the same Redis. Wait at least five seconds for one token to return. The dashboard reads worker-local counters from the primary gateway. The peer has its own analytics at `$PEER/admin/analytics/overview`.

After six seconds, send one request through the peer and then immediately through the primary. Expect `200` then `429`, showing that both consumed from the same refill. To check a quota outage and restore the lab afterward:

```bash
lab stop redis
for host in "$API" "$PEER"; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$host/proxy/demo/echo"
done
lab start redis
lab exec -T redis redis-cli PING
```

Both proxy responses return `503` while the quota store is down. Public liveness remains available. The lab's Redis is ephemeral, so its quota state starts fresh after restart. Retry a request against both gateways once Redis answers `PONG`.

### 3. Routing strategies

```bash
for service in demo weighted; do
  for i in {1..8}; do
    curl -sS -D - -o /dev/null -H "X-API-Key: $DEMO_KEY" \
      "$API/proxy/$service/echo" | grep -i '^x-demo-instance:'
  done
done

curl -sS -D .manual-testing/slow.headers -o /dev/null \
  -H "X-API-Key: $DEMO_KEY" "$API/proxy/least/slow?seconds=4" &
slow_pid=$!
for i in {1..10}; do
  curl -fsS -H "X-API-Key: $ADMIN_KEY" "$API/admin/analytics/services/least" |
    grep -q '"active_requests":1' && break
  sleep 0.1
done
curl -sS -D - -o /dev/null -H "X-API-Key: $DEMO_KEY" "$API/proxy/least/echo" |
  grep -i '^x-demo-instance:'
wait "$slow_pid"
grep -i '^x-demo-instance:' .manual-testing/slow.headers
```

Expect alternating instances for `demo`, six `a` and two `b` responses for `weighted`, and different origins for the overlapping slow and fast `least` requests. On **Services**, confirm the strategies. On **Upstream health**, compare active requests and instance attempts.

### 4. Passive health, active health and recovery

```bash
for i in {1..2}; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/passive/flaky"
done
curl -fsS http://127.0.0.1:8101/health
curl -fsS -H "X-API-Key: $ADMIN_KEY" "$API/admin/analytics/services/passive"
```

Instance `a` reports `200` on its probe endpoint but `503` on `/flaky`. The first real `503` excludes it. The analytics response should show `backend-1` unhealthy before two successful probes restore it, roughly 10–20 seconds later. `backend-1` means the first instance in a service's own configuration.

```bash
lab stop upstream-b
sleep 2
curl -fsS -H "X-API-Key: $ADMIN_KEY" "$API/admin/analytics/services/demo"
curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/demo/echo"
lab stop upstream
sleep 2
curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/demo/echo"
lab start upstream upstream-b
```

After stopping `b`, `demo` should report it unhealthy and serve from `a`. With both stopped, expect `503` and `No healthy upstream instances`. After startup and two successful probes, both instances become routable again. Watch **Upstream health** for state changes and allow one dashboard refresh. Repeat the next section only once both direct health URLs return `200`.

### 5. Safe failover and unsafe replay prevention

```bash
lab stop upstream-b
for i in {1..4}; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/failover/echo"
done
for i in {1..4}; do
  curl -si -H "X-API-Key: $DEMO_KEY" -X POST --data 'once' "$API/proxy/failover/echo"
done
curl -fsS -H "X-API-Key: $METRICS_KEY" "$API/metrics" |
  grep '^gateforge_failover_total{'
lab start upstream-b
```

This service leaves health exclusion and its breaker off so the failed destination is still selected. GETs should arrive at `a` with `200`, including retries after failed connects to `b`. Expect POSTs selecting `b` to return `502`, and POSTs selecting `a` to return `200`. Inspect the primary logs for `retries:1` on completed failed-over GETs and `retries:0` for POSTs. Upstream HTTP `503` responses in the passive and breaker examples are passed through as responses.

### 6. Cache TTL and invalidation

```bash
url="$API/proxy/catalog/echo?trial=$(date +%s)"
curl -si -H "X-API-Key: $DEMO_KEY" "$url"
curl -si -H "X-API-Key: $DEMO_KEY" "$url"
sleep 9
curl -si -H "X-API-Key: $DEMO_KEY" "$url"
curl -si -H "X-API-Key: $DEMO_KEY" --data 'update' "$url"
curl -si -H "X-API-Key: $DEMO_KEY" "$url"
curl -si -H "X-API-Key: $ADMIN_KEY" -X DELETE "$API/admin/cache/catalog"
curl -si -H "X-API-Key: $DEMO_KEY" "$url"
```

Expect `MISS`, `HIT` with the same origin and sequence, then `MISS` after the eight-second TTL. The POST invalidates existing entries and the next GET misses. Admin invalidation returns `204` and the subsequent GET misses again. On **Cache**, observe counters and try **Invalidate** with confirmation.

For cross-replica invalidation, follow the initial primary `MISS` with a peer `HIT` for the same key and URL. Send the POST to the primary immediately, then repeat the peer GET. Expect `MISS` with a new origin or sequence even though the original entry's eight-second TTL had time left. Repeat with an admin DELETE on one replica and a read on the other.

For client isolation, use a unique URL and the client-scoped service:

```bash
path="/proxy/private-catalog/echo?trial=$(date +%s)"
curl -si -H "X-API-Key: $DEMO_KEY" "$API$path"
curl -si -H "X-API-Key: $DEMO_KEY" "$PEER$path"
curl -si -H "X-API-Key: $LIMITED_KEY" "$PEER$path"
curl -si -H "X-API-Key: $LIMITED_KEY" "$API$path"
```

Expect `MISS, HIT, MISS, HIT`. Each client can reuse its own entry across gateways. In the offline dashboard, select **API playground → Cached read** and send twice. Expect `MISS` then `HIT`. Choose **Cache → Invalidate → Clear cache**, return to the same cached read, and send again. Expect `MISS`.

### 7. Circuit transitions

```bash
for i in {1..4}; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/resilient/flaky"
done
curl -fsS -H "X-API-Key: $ADMIN_KEY" "$API/admin/analytics/services/resilient"
sleep 13
for i in {1..3}; do
  curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/resilient/echo"
done
lab logs --since 2m gateway | grep circuit_transition
```

Instance `a` returns two `503` responses and opens its circuit. While open, `b` serves traffic. After the 12-second cooldown, a successful trial on `/echo` closes the circuit. The logs show the half-open transition even if a dashboard refresh misses that brief state. To hold the trial open for inspection, use `/slow?seconds=5` on the next eligible request after waiting for cooldown. Trying `/flaky` instead on the half-open instance reopens the circuit.

### 8. Logs, metrics and dashboards

```bash
curl -si -H "X-API-Key: $DEMO_KEY" "$API/proxy/demo/echo"
lab logs --since 1m gateway
curl -fsS -H "X-API-Key: $METRICS_KEY" "$API/metrics" | grep '^gateforge_' | head -20
```

Find the response's `X-Request-ID` in the gateway completion record. Compare method, service, status, duration, backend ordinal, cache status and retries. The raw key and response body should be absent. Prometheus **Targets** should show `gateway:8000` as **UP**. In the query UI try `sum by (service) (increase(gateforge_http_requests_total[5m]))`, `gateforge_upstream_healthy`, `gateforge_circuit_state` and `gateforge_failover_total`. In Grafana select **Last 15 minutes** and refresh after at least two scrape intervals. Fast transitions can fall between scrapes. Check the structured logs for the complete sequence. Prometheus scrapes the primary only in this lab.

#### Verify the Grafana percentage axis

With the lab running, use `lab restart grafana` if the dashboard was open before the provisioning change. Open [GateForge Overview](http://127.0.0.1:3000/d/gateforge-overview/gateforge-overview) and select **Last 5 minutes**. To create fresh, paired cache misses and hits on the primary:

```bash
run=$(date +%s)
for i in {1..5}; do
  for attempt in 1 2; do
    curl -fsS -D - -o /dev/null -H "X-API-Key: $DEMO_KEY" \
      "$API/proxy/catalog/echo?grafana=$run-$i" | grep -i '^x-gateforge-cache:'
  done
  sleep 5
done
```

Each pair should report `MISS` then `HIT`. Refresh the dashboard and hover over the recent **Cache hit ratio** points. The axis runs from 0% to 100%. Paired traffic in a quiet scrape window produces about 50%. Other traffic and scrape boundaries can change individual points. The panel divides hits by hits plus misses, excluding bypasses. The 5xx share also uses a 0–100% axis. Latency uses seconds, traffic and quota rejections use requests per second, active requests use counts, and each health or breaker series uses 0 or 1.

Open each page in both dashboards: **Overview**, **Services**, **Upstream health**, **API playground**, **Rate limiting**, **Cache**, and **Monitoring and docs**. In live mode, use the playground to send `GET` to `demo` at `/echo`, and use the Rate limiting page to burst against `burst`. In offline mode, send a sample request, inspect the **Simulated response** message, and use DevTools → Network to confirm that the app makes no Fetch/XHR or WebSocket requests. External documentation links are explicit navigations.

## Acceptance checklist

- [ ] Both gateways, both upstreams, both dashboards and monitoring are reachable on loopback. Redis responds inside Compose.
- [ ] Unauthenticated and unauthorized calls return `401` and `403`. Ready gateway version and OpenAPI agree.
- [ ] Proxy forwards repeated query parameters and request body. Round robin, 3:1 weights and least-active routing behave as described.
- [ ] The same quota is enforced and refilled across both gateways. Both fail closed when quota Redis is down and serve again after it recovers.
- [ ] Passive and active exclusion work, all unavailable returns `503`, and recovered instances rejoin.
- [ ] GET fails over after a connection failure. POST returns a failure without replay, and logs corroborate.
- [ ] Cache HIT, TTL, client isolation, and cross-gateway write and admin invalidation are visible. Clearing the demo cache makes the next read a MISS.
- [ ] Breaker opens, allows a half-open trial and closes on success.
- [ ] Request IDs correlate responses and logs. Prometheus is scraping and Grafana shows traffic.
- [ ] All dashboard pages are usable in live and offline modes. The offline playground stays in the browser.

Leave the running lab available while testing. When finished, `lab stop` stops only its containers and `lab start` resumes them. `lab down` removes its containers and network while keeping monitoring data.
