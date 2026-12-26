"""Run the disposable two-upstream, two-gateway smoke test against Docker Compose."""

import json
import os
import shlex
import subprocess
import time
import uuid
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

CAPACITY = 64


def command(*args, env=None, capture=False, check=True, timeout=300):
    result = subprocess.run(args, env=env, text=True, capture_output=capture, check=check, timeout=timeout)
    return result.stdout.strip() if capture else None


def request(address, path, key=None, method="GET"):
    opener = build_opener(ProxyHandler({}))
    headers = {"X-API-Key": key} if key else {}
    try:
        response = opener.open(Request(f"http://{address}{path}", headers=headers, method=method), timeout=2)
    except HTTPError as exc:
        response = exc
    with response:
        return response.status, response.headers


def until(check, timeout=8, interval=0.25):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except OSError:
            pass
        time.sleep(interval)
    raise AssertionError("Service did not reach expected state before the smoke-test deadline")


def check_cache(compose, primary, secondary, key, admin):
    def get(address=primary):
        status, headers = request(address, "/proxy/catalog/echo", key)
        assert status == 200, status
        return headers.get("X-GateForge-Cache"), headers.get("X-Demo-Sequence"), headers.get("X-Demo-Instance")

    state, *origin = get()
    assert state == "MISS", state
    assert get() == ("HIT", *origin)
    assert get(secondary) == ("HIT", *origin), "the second gateway should share the Redis cache"

    assert request(primary, "/proxy/catalog/echo", key, "POST")[0] == 200
    assert get(secondary)[0] == "MISS", "a write through one gateway should invalidate for both"

    assert request(primary, "/admin/cache", key)[0] == 403
    assert request(primary, "/admin/cache", admin)[0] == 200
    assert request(primary, "/admin/cache/catalog", admin, "DELETE")[0] == 204
    assert get()[0] == "MISS"

    compose("stop", "cache-redis")
    assert get()[0] == "BYPASS"
    status, headers = request(primary, "/proxy/catalog/echo", key)
    assert status == 200 and headers.get("X-RateLimit-Remaining"), "the rate limiter must be unaffected"
    compose("start", "cache-redis")
    until(lambda: get()[0] == "HIT")


def check_breaker(compose, primary, key):
    def call(path):
        status, headers = request(primary, f"/proxy/resilient/{path}", key)
        return status, headers.get("X-Demo-Instance")

    # Instance a answers 503 on this path; after two such replies its circuit opens.
    first = [call("flaky") for _ in range(4)]
    assert [status for status, _ in first].count(503) == 2, first
    assert [call("flaky") for _ in range(4)] == [(200, "b")] * 4

    # After the recovery timeout a successful trial closes the circuit.
    until(lambda: call("echo") == (200, "a"), timeout=12, interval=0.5)

    # Refused connections fail over for GET while they open the circuit again.
    compose("stop", "upstream")
    assert [call("echo") for _ in range(6)] == [(200, "b")] * 6
    compose("start", "upstream")
    until(lambda: call("echo") == (200, "a"), timeout=12, interval=0.5)


def main():
    project = f"gateforge-smoke-{uuid.uuid4().hex[:8]}"
    cli = shlex.split(os.environ.get("GATEFORGE_COMPOSE_COMMAND", "docker compose"))
    env = {**os.environ, "GATEFORGE_API_KEYS": "[]", "GATEFORGE_GATEWAY_PORT": "",
           "GATEFORGE_RATE_LIMIT_CAPACITY": str(CAPACITY), "GATEFORGE_RATE_LIMIT_REFILL_RATE": "0.01",
           "GATEFORGE_SERVICE_RATE_LIMITS": "{}"}

    def compose(*args, **kwargs):
        return command(*cli, "--project-name", project, *args, env=env, **kwargs)

    replica = None
    try:
        compose("config", "--quiet")
        compose("build")
        credentials = [json.loads(compose("run", "--rm", "-T", "--no-deps", "gateway", "python", "-m",
                                          "gateforge.keygen", "--client", client, *grants, capture=True))
                       for client, grants in (
                           ("routing", ("--service", "demo")), ("distributed", ("--service", "demo")),
                           ("caching", ("--service", "catalog")), ("breaking", ("--service", "resilient")),
                           ("operator", ("--admin",)))]
        env["GATEFORGE_API_KEYS"] = json.dumps([credential["record"] for credential in credentials])
        routing, distributed, caching, breaking, operator = (item["api_key"] for item in credentials)
        compose("up", "--wait", "--wait-timeout", "45")
        primary = compose("port", "gateway", "8000", capture=True)
        assert request(primary, "/health")[0] == 200

        def backend():
            status, headers = request(primary, "/proxy/demo/echo", routing)
            return headers.get("X-Demo-Instance") if status == 200 else None

        seen = set()

        def saw_both():
            seen.add(backend())
            return {"a", "b"} <= seen

        until(saw_both)
        compose("stop", "upstream")
        until(lambda: backend() == "b")
        assert [backend() for _ in range(3)] == ["b"] * 3
        compose("start", "upstream")
        until(lambda: backend() == "a")

        replica = compose("run", "--rm", "-d", "--no-deps", "--publish", "127.0.0.1::8000", "gateway", capture=True)
        secondary = command("docker", "port", replica, "8000/tcp", capture=True)
        until(lambda: request(secondary, "/health")[0] == 200)
        check_cache(compose, primary, secondary, caching, operator)
        check_breaker(compose, primary, breaking)
        for index in range(CAPACITY):
            address = (primary, secondary)[index % 2]
            assert request(address, "/proxy/demo/echo", distributed)[0] == 200
        for address in (primary, secondary):
            assert request(address, "/proxy/demo/echo", distributed)[0] == 429
        print("Compose smoke passed: health-based routing and recovery, shared cache with invalidation and "
              "outage bypass, circuit breaking and recovery, and a shared Redis quota across two gateways")
    finally:
        if replica:
            command("docker", "stop", replica, check=False)
        compose("down", "--volumes", "--remove-orphans", check=False)


if __name__ == "__main__":
    main()
