# Local benchmark report

Two sets of measurements were recorded on 2026-12-26. The v0.2.0 comparison uses the commits named below. The earlier v0.1.0 measurements are retained separately. [Benchmark runner](../benchmarks/run.py)

## Reproduce

From the repository root with Python 3.11+ and Docker:

```bash
python -m pip install -e '.[redis]'
docker run --rm -d --name gateforge-benchmark-redis -p 127.0.0.1::6379 redis:7-alpine
export GATEFORGE_BENCHMARK_REDIS_URL="redis://$(docker port gateforge-benchmark-redis 6379/tcp)/0"
python -m benchmarks.run --concurrency 4 --duration 3 --warmup 1 --repeats 2 --payload-bytes 1024 \
  --output /tmp/gateforge-benchmark.json
docker stop gateforge-benchmark-redis
unset GATEFORGE_BENCHMARK_REDIS_URL
```

Use a dedicated Redis instance and an otherwise idle development host. The runner starts and cleans up its own loopback origins and gateways, generates an ephemeral key in memory, and writes status and timing samples to the chosen path. It accepts at most eight concurrent clients. It does not record keys, configuration URLs, hostnames, or response bodies in its output.

## v0.2.0 release verification

Measured on 2026-12-26 UTC using the baseline commit `c3fb097` and the release candidate `f215685`. Both reported GateForge 0.2.0. The runs used the same i5-8365U host, Ubuntu 26.04.1 LTS, Python 3.12.16, HTTPX 0.29.0, Redis 7.4.12, four clients, and 1 KiB responses. Each scenario ran in two three-second windows, with one-second warmups for steady-state scenarios.

[Baseline raw results](../benchmarks/results/v0.2.0-c3fb097.json) · [Candidate raw results](../benchmarks/results/v0.2.0-f215685.json)

| Scenario | Baseline req/s | Candidate req/s | Baseline p95 ms | Candidate p95 ms |
| --- | ---: | ---: | ---: | ---: |
| Direct upstream | 426.00–842.68 | 564.28–652.73 | 8.10–20.98 | 8.24–8.57 |
| Authenticated forwarding | 292.40–339.95 | 334.16–339.18 | 16.31–21.48 | 14.45–16.53 |
| Memory client and service quotas | 191.12–259.06 | 319.26–341.09 | 28.28–34.58 | 15.68–16.86 |
| Redis quotas across two gateway processes | 288.00–356.85 | 307.93–366.59 | 24.68–29.50 | 18.30–24.95 |
| Uncached | 222.34–228.01 | 341.31–345.27 | 32.86–51.77 | 15.20–16.70 |
| Warm memory cache | 463.50–586.68 | 486.21–489.02 | 9.04–10.01 | 8.25–9.08 |
| Round robin, two upstreams | 326.24–336.57 | 294.94–330.60 | 15.66–19.00 | 17.14–18.56 |
| One upstream stopped | 306.85–329.25 | 347.47–354.45 | 17.90–18.36 | 15.03–16.07 |
| Upstream restart and recovery | 296.64–321.81 | 307.62–323.21 | 17.56–19.13 | 16.03–18.61 |

All 19,291 baseline requests and 20,586 candidate requests returned HTTP 200 in the measured windows. Separate quota checks produced the expected 429 responses. The raw results include p50, p99, CPU, RSS, and recovery observations.

The windows ran sequentially, and the direct-upstream control varied substantially. These runs show local behavior under the defined workload. They do not establish a speedup, a regression, or production capacity.

## Historical v0.1.0 results

Measured on 2026-12-26 with GateForge 0.1.0. [Historical raw results](../benchmarks/results/release-local.json)

### Environment and method

| Item | Recorded value |
| --- | --- |
| CPU and memory | Intel Core i5-8365U, 8 logical CPUs available, 7,344,144 kB reported RAM |
| OS | Ubuntu 26.04.1 LTS, Linux 7.0.0-56-generic |
| Runtime | Python 3.12.16, HTTPX 0.29.0, Redis 7.4.12, GateForge package 0.1.0 at release review |
| Workload | Four concurrent closed-loop clients. GET, empty request body, 1,024-byte response. Reused HTTP connections within each window. |
| Windows | Two 3-second windows per row. One second of warm-up before steady-state windows. Failure and recovery windows started without a new warm-up. |
| Gateway | One Uvicorn worker per process. Most rows use one gateway. Distributed mode alternates between two processes sharing the same Redis quota. |
| Quotas and cache | 10,000 capacity and 10,000 tokens/s for measured client and optional service quotas. Cached mode uses a warmed 120-second memory cache. |
| Failure case | Two round-robin origins, 200 ms probes, failure threshold 1, recovery threshold 2. Circuit breaking disabled to isolate routing and health recovery. |

Basic forwarding uses one URL and GateForge's mandatory API-key and default in-memory quota checks. The memory quota row enables a second service bucket. The cached and uncached rows share a process and origin.

### Results

The table shows the range across the two repetitions. Latency is nearest-rank for successful responses. Throughput includes all attempts over measured wall time, including in-flight drain. The infrastructure error count includes transport failures and HTTP 5xx. Expected 429s are a separate column. CPU and RSS are the highest per-process readings across repetitions for gateway workers, or for the origin in the direct row. CPU is expressed as a share of one logical core. Origin samples for other rows are in the raw JSON. Redis and client CPU/RSS were not sampled.

| Scenario | Req/s | P50 ms | P95 ms | P99 ms | Infra errors / requests | 429 | CPU | Sampled peak RSS MiB |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Direct upstream | 922.2–923.1 | 3.18–3.19 | 3.57–3.58 | 3.98–4.34 | 0 / 5,541 | 0 | 29.0% | 41.7 |
| Basic authenticated forwarding | 543.6–553.0 | 7.12–7.22 | 7.94–7.98 | 8.99–9.34 | 0 / 3,295 | 0 | 99.8% | 52.6 |
| Memory client and service quotas | 443.3–541.5 | 7.27–8.98 | 8.24–10.39 | 9.33–11.73 | 0 / 2,959 | 0 | 99.8% | 52.6 |
| Redis quotas, two gateway processes | 478.3–517.6 | 7.12–7.19 | 10.74–14.53 | 15.46–16.40 | 0 / 2,996 | 0 | 88.2% | 59.1 |
| Uncached | 456.1–461.2 | 8.52–8.68 | 9.32–9.41 | 10.29–10.60 | 0 / 2,757 | 0 | 99.8% | 52.7 |
| Warm memory cache | 689.5–692.8 | 4.25–4.27 | 4.76–4.77 | 5.14–5.27 | 0 / 4,152 | 0 | 48.9% | 52.7 |
| Round robin, two upstreams | 349.1–444.6 | 8.80–10.39 | 10.30–17.77 | 11.31–19.89 | 0 / 2,387 | 0 | 100.0% | 53.5 |
| One upstream stopped | 451.1–455.0 | 8.67–8.68 | 9.82–10.17 | 10.37–13.29 | 0 / 2,723 | 0 | 99.9% | 53.6 |
| Upstream restart and recovery | 403.6–431.8 | 8.96–9.61 | 10.41–11.65 | 11.92–14.94 | 0 / 2,511 | 0 | 100.2% | 53.6 |

All 29,321 measured requests returned HTTP 200. Separate six-request quota checks returned three 200s followed by three 429s for both the memory limiter and the distributed Redis limiter.

The warm cache returned 4,152 hits over both windows. The two round-robin windows served 526/525 and 668/668 responses on origins A/B. The surviving origin handled every request in the two stopped-instance windows. The restarted origin first served a response about 751 ms and 753 ms into the respective recovery windows. Those windows started just after launching the replacement origin. The stop was graceful and completed before measuring the outage window.

These are short loopback observations under one workload on a shared machine. They are sensitive to host scheduling, connection behavior, process count and load generation. They demonstrate reproducible local behavior and do not establish production capacity, availability, or response-time objectives.
