"""Bounded, closed-loop benchmark. Run with python -m benchmarks.run --help."""

import argparse
import asyncio
import json
import math
import os
import platform
import socket
import sys
import time
from collections import Counter
from contextlib import AsyncExitStack, asynccontextmanager
from datetime import datetime, timezone
from itertools import count
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from gateforge import __version__
from gateforge.auth import generate_key, hash_key

LIMIT = {"capacity": 10_000, "refill_rate": 10_000}


def ephemeral_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def healthy(url, process):
    async with httpx.AsyncClient(trust_env=False, timeout=1) as client:
        async with asyncio.timeout(10):
            while process.returncode is None:
                try:
                    if (await client.get(url + "/health")).is_success:
                        return
                except httpx.HTTPError:
                    pass
                await asyncio.sleep(0.05)
    raise RuntimeError("A benchmark process stopped during startup")


@asynccontextmanager
async def serve(module, port=None, *, wait=True, **settings):
    port = port or ephemeral_port()
    url = f"http://127.0.0.1:{port}"
    env = {key: value for key, value in os.environ.items() if not key.startswith("GATEFORGE_")}
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "uvicorn", module, "--workers", "1", "--host", "127.0.0.1", "--port", str(port),
        "--no-proxy-headers", "--no-access-log", "--log-level", "warning", env={**env, **settings},
    )
    try:
        if wait:
            await healthy(url, process)
        yield url, process.pid
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                process.kill()
                await process.wait()


def process_sample(pid):
    try:
        stat = Path(f"/proc/{pid}/stat").read_text().rsplit(") ", 1)[1].split()
        cpu = (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")
        rss = int(stat[21]) * os.sysconf("SC_PAGE_SIZE")
        return cpu, rss
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def percentile(ordered, fraction):
    index = max(0, math.ceil(len(ordered) * fraction) - 1)
    return round(ordered[index] / 1000, 3) if ordered else None


async def window(urls, key, concurrency, duration, processes):
    samples = []
    responses_by_instance = Counter()
    cache = Counter()
    first_instance_ms = {}
    initial = {name: process_sample(pid) for name, pid in processes.items()}
    last = dict(initial)
    peak_rss = {name: sample[1] for name, sample in initial.items() if sample is not None}
    next_request = count()
    headers = {"X-API-Key": key} if key else {}

    async with httpx.AsyncClient(trust_env=False, timeout=3, limits=httpx.Limits(max_connections=concurrency)) as client:
        start = time.perf_counter()
        end = start + duration

        async def drive():
            while time.perf_counter() < end:
                url = urls[next(next_request) % len(urls)]
                began = time.perf_counter()
                status = 0  # Transport or timeout failure, distinct from an HTTP status.
                try:
                    response = await client.get(url, headers=headers)
                except httpx.HTTPError:
                    observed = time.perf_counter()
                else:
                    observed = time.perf_counter()
                    status = response.status_code
                    instance = response.headers.get("X-Benchmark-Instance")
                    if instance in {"a", "b"}:
                        responses_by_instance[instance] += 1
                        first_instance_ms.setdefault(instance, round((observed - start) * 1000, 3))
                    outcome = response.headers.get("X-GateForge-Cache")
                    if outcome in {"HIT", "MISS", "BYPASS"}:
                        cache[outcome] += 1
                samples.append((round((observed - began) * 1_000_000), status))

        def sample_processes():
            for name, pid in processes.items():
                value = process_sample(pid)
                if value is not None:
                    last[name] = value
                    peak_rss[name] = max(peak_rss.get(name, 0), value[1])

        async def monitor():
            while time.perf_counter() < end:
                await asyncio.sleep(0.1)
                sample_processes()

        sampler = asyncio.create_task(monitor())
        try:
            await asyncio.gather(*(drive() for _ in range(concurrency)))
        finally:
            sampler.cancel()
            await asyncio.gather(sampler, return_exceptions=True)
        elapsed = time.perf_counter() - start
        sample_processes()

    counts = Counter(status for _, status in samples)
    successful = sorted(when for when, status in samples if 200 <= status < 300)
    total = len(samples)
    infra_errors = sum(number for status, number in counts.items() if status == 0 or status >= 500)
    resources = {}
    for name, first in initial.items():
        final = last[name]
        if first is not None and final is not None:
            resources[name] = {"cpu_pct_of_one_core": round((final[0] - first[0]) * 100 / elapsed, 2),
                               "sampled_peak_rss_mib": round(peak_rss[name] / 1024**2, 2)}
    return {
        "elapsed_seconds": round(elapsed, 6), "requests": total, "rps": round(total / elapsed, 2),
        "successful_rps": round(len(successful) / elapsed, 2),
        "successful_latency_ms": {f"p{int(p * 100)}": percentile(successful, p) for p in (0.50, 0.95, 0.99)},
        "infrastructure_errors": infra_errors, "infrastructure_error_pct": round(infra_errors * 100 / max(total, 1), 3),
        "rate_limited": counts[429], "responses": dict(sorted(counts.items())),
        "responses_by_instance": dict(responses_by_instance), "first_instance_ms": first_instance_ms,
        "cache_outcomes": dict(cache), "process_resources": resources, "samples_us_and_status": samples,
    }


def environment():
    cpu = platform.processor()
    cpu_info = Path("/proc/cpuinfo")
    if cpu_info.exists():
        cpu = next((line.split(":", 1)[1].strip() for line in cpu_info.read_text().splitlines()
                    if line.startswith("model name")), cpu)
    memory = Path("/proc/meminfo")
    return {"cpu_model": cpu, "logical_cpus": os.cpu_count(),
            "available_logical_cpus": len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count(),
            "memory": memory.read_text().splitlines()[0].split(":", 1)[1].strip() if memory.exists() else None,
            "os": platform.freedesktop_os_release().get("PRETTY_NAME") if sys.platform == "linux" else platform.system(),
            "kernel": platform.release(), "python": platform.python_version(), "httpx": httpx.__version__,
            "gateforge": __version__, "gateway_workers_per_process": 1}


async def run(args):
    from redis.asyncio import Redis

    async with Redis.from_url(args.redis_url, socket_connect_timeout=1, socket_timeout=1) as redis:
        redis_version = (await redis.info("server"))["redis_version"]
    key_id, key = generate_key()
    record = {"id": key_id, "client": "bench-" + uuid4().hex, "hash": "sha256:" + hash_key(key).hex(),
              "services": ["*"]}
    report = {"recorded_utc": datetime.now(timezone.utc).isoformat(), "environment": environment(),
              "settings": {"concurrency": args.concurrency, "window_seconds": args.duration, "warmup_seconds": args.warmup,
                           "repeats": args.repeats, "request_body_bytes": 0, "response_body_bytes": args.payload_bytes,
                           "cache": "memory, 120 s TTL", "default_quota": LIMIT, "service_quota": LIMIT,
                           "redis_server_version": redis_version, "distribution": "round_robin", "health_interval_seconds": 0.2,
                           "health_thresholds": {"failure": 1, "recovery": 2},
                           "circuit": "disabled for the failure benchmark to isolate health and failover"}, "runs": {}}

    def gateway(routes, *, redis=False, quotas=False):
        limits = {name: LIMIT for name in routes} if quotas else {}
        if quotas:
            limits["limited"] = {"capacity": 3, "refill_rate": 0.1}
        settings = {"GATEFORGE_UPSTREAMS": json.dumps(routes), "GATEFORGE_API_KEYS": json.dumps([record]),
                    "GATEFORGE_LOG_LEVEL": "OFF", "GATEFORGE_RATE_LIMIT_CAPACITY": str(LIMIT["capacity"]),
                    "GATEFORGE_RATE_LIMIT_REFILL_RATE": str(LIMIT["refill_rate"]),
                    "GATEFORGE_SERVICE_RATE_LIMITS": json.dumps(limits),
                    "GATEFORGE_RATE_LIMIT_BACKEND": "redis" if redis else "memory"}
        if redis:
            settings["GATEFORGE_REDIS_URL"] = args.redis_url
        return serve("gateforge.main:app", **settings)

    def origin(instance, port=None, *, wait=True):
        return serve("benchmarks.upstream:app", port, wait=wait, BENCHMARK_INSTANCE=instance,
                     BENCHMARK_PAYLOAD_BYTES=str(args.payload_bytes))

    async def measure(name, urls, processes, *, repeat=None, token=key, warm=True):
        for _ in range(repeat or args.repeats):
            if warm:
                await window(urls, token, args.concurrency, args.warmup, {})
            result = await window(urls, token, args.concurrency, args.duration, processes)
            report["runs"].setdefault(name, []).append(result)
            print(f"{name}: {result['requests']} requests, {result['rps']} req/s, HTTP counts {result['responses']}", flush=True)

    def paths(service, *addresses):
        return [f"{address}/proxy/{service}/data" for address in addresses]

    async def check_quota(*addresses):
        urls = paths("limited", *addresses)
        async with httpx.AsyncClient(trust_env=False, timeout=3) as client:
            return [(await client.get(urls[i % len(urls)], headers={"X-API-Key": key})).status_code for i in range(6)]

    async with origin("b") as (b, b_pid), AsyncExitStack() as first:
        port_a = ephemeral_port()
        a, a_pid = await first.enter_async_context(origin("a", port_a))
        await measure("direct", [a + "/data"], {"upstream-a": a_pid}, token=None)
        async with gateway({"demo": a}) as (proxy, pid):
            await measure("basic_forwarding", paths("demo", proxy), {"gateway": pid, "upstream-a": a_pid})
        routes = {"demo": a, "limited": a}
        async with gateway(routes, quotas=True) as (proxy, pid):
            await measure("memory_client_and_service_quota", paths("demo", proxy), {"gateway": pid, "upstream-a": a_pid})
            report["memory_quota_check"] = await check_quota(proxy)
        async with gateway(routes, quotas=True, redis=True) as (one, pid), gateway(routes, quotas=True, redis=True) as (two, other):
            await measure("redis_distributed_quota", paths("demo", one, two),
                          {"gateway-a": pid, "gateway-b": other, "upstream-a": a_pid})
            report["redis_quota_check"] = await check_quota(one, two)
        cached = {"instances": [a], "health_check": None, "circuit_breaker": None, "cache": {"ttl": 120}}
        async with gateway({"uncached": a, "cached": cached}) as (proxy, pid):
            for service in ("uncached", "cached"):
                await measure(service, paths(service, proxy), {"gateway": pid, "upstream-a": a_pid})
        pool = {"instances": [a, b], "circuit_breaker": None,
                "health_check": {"interval": 0.2, "timeout": 0.5, "failure_threshold": 1,
                                 "recovery_threshold": 2, "jitter": 0}}
        async with gateway({"pool": pool}) as (proxy, pid):
            await measure("round_robin", paths("pool", proxy), {"gateway": pid, "upstream-a": a_pid, "upstream-b": b_pid})
            for _ in range(args.repeats):
                await first.aclose()
                await measure("upstream_stopped", paths("pool", proxy), {"gateway": pid, "upstream-b": b_pid}, repeat=1, warm=False)
                _, a_pid = await first.enter_async_context(origin("a", port_a, wait=False))
                await measure("upstream_recovering", paths("pool", proxy),
                              {"gateway": pid, "upstream-a": a_pid, "upstream-b": b_pid}, repeat=1, warm=False)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-url", default=os.environ.get("GATEFORGE_BENCHMARK_REDIS_URL", "redis://127.0.0.1:6379/0"))
    parser.add_argument("--concurrency", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--duration", type=int, default=3, choices=range(1, 31))
    parser.add_argument("--warmup", type=int, default=1, choices=range(1, 11))
    parser.add_argument("--repeats", type=int, default=2, choices=range(1, 6))
    parser.add_argument("--payload-bytes", type=int, default=1024)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    redis = urlsplit(args.redis_url)
    if redis.scheme not in {"redis", "rediss"} or redis.hostname not in {"127.0.0.1", "localhost", "::1"}:
        parser.error("The benchmark uses a disposable loopback Redis instance")
    if not 1 <= args.payload_bytes <= 65_536:
        parser.error("The response payload must be between 1 and 65,536 bytes")
    result = asyncio.run(run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, separators=(",", ":")) + "\n", encoding="utf-8")
    for check in ("memory_quota_check", "redis_quota_check"):
        if result[check] != [200, 200, 200, 429, 429, 429]:
            raise SystemExit(f"Unexpected quota check result in {check}. See {args.output}")


if __name__ == "__main__":
    main()
