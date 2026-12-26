"""Exercise the optional monitoring profile with disposable local keys and volumes."""

import base64
import json
import os
import secrets
import shlex
import tempfile
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from compose_smoke import command, request, until


def get_json(address, path, headers=None):
    opener = build_opener(ProxyHandler({}))
    with opener.open(Request(f"http://{address}{path}", headers=headers or {}), timeout=3) as response:
        return json.load(response)


def main(secret_dir):
    cli = shlex.split(os.environ.get("GATEFORGE_COMPOSE_COMMAND", "docker compose"))
    project = f"gateforge-monitor-{uuid4().hex[:8]}"
    metrics_file = Path(secret_dir, "metrics-key")
    password_file = Path(secret_dir, "grafana-password")
    password = secrets.token_urlsafe(24)
    password_file.write_text(password)
    password_file.chmod(0o444)
    env = {**os.environ, "GATEFORGE_API_KEYS": "[]", "GATEFORGE_GATEWAY_PORT": "", "GATEFORGE_GRAFANA_PORT": "",
           "GATEFORGE_PROMETHEUS_PORT": "", "GATEFORGE_METRICS_KEY_FILE": str(metrics_file),
           "GATEFORGE_GRAFANA_PASSWORD_FILE": str(password_file), "GATEFORGE_RATE_LIMIT_CAPACITY": "20",
           "GATEFORGE_SERVICE_RATE_LIMITS": "{}"}

    def compose(*args, **kwargs):
        return command(*cli, "--project-name", project, "--profile", "monitoring", *args, env=env, **kwargs)

    try:
        compose("pull", "prometheus", "grafana", timeout=900)
        compose("build")
        credentials = [json.loads(compose("run", "--rm", "-T", "--no-deps", "gateway", "python", "-m",
                                          "gateforge.keygen", "--client", client, *grants, capture=True))
                       for client, grants in (("reader", ("--service", "catalog")), ("scraper", ("--metrics",)))]
        reader, scraper = (credential["api_key"] for credential in credentials)
        metrics_file.write_text(scraper)
        metrics_file.chmod(0o444)
        env["GATEFORGE_API_KEYS"] = json.dumps([credential["record"] for credential in credentials])
        compose("config", "--quiet")
        compose("up", "--wait", "--wait-timeout", "90")
        gateway = compose("port", "gateway", "8000", capture=True)
        prometheus = compose("port", "prometheus", "9090", capture=True)
        grafana = compose("port", "grafana", "3000", capture=True)
        assert all(address.startswith("127.0.0.1:") for address in (gateway, prometheus, grafana))
        assert request(gateway, "/metrics")[0] == 401
        assert request(gateway, "/admin/analytics/overview", scraper)[0] == 403
        for expected in ("MISS", "HIT"):
            status, headers = request(gateway, "/proxy/catalog/echo", reader)
            assert status == 200 and headers.get("X-GateForge-Cache") == expected, (status, expected)

        def query(metric):
            return "/api/v1/query?" + urlencode({"query": metric})

        def sampled(count):
            result = get_json(prometheus, query('gateforge_http_requests_total{service="catalog",status_class="2xx"}'))
            return any(float(series["value"][1]) == count for series in result["data"]["result"])

        until(lambda: sampled(2), timeout=20)
        # Prometheus needs a baseline for both counters before a rate can include new samples.
        for expected in ("MISS", "HIT"):
            status, headers = request(gateway, "/proxy/catalog/echo?round=2", reader)
            assert status == 200 and headers.get("X-GateForge-Cache") == expected, (status, expected)
        until(lambda: sampled(4), timeout=20)
        auth = {"Authorization": "Basic " + base64.b64encode(f"admin:{password}".encode()).decode()}
        dashboard = get_json(grafana, "/api/dashboards/uid/gateforge-overview", auth)
        assert len(dashboard["dashboard"]["panels"]) == 8
        datasource = "/api/datasources/proxy/uid/gateforge-prometheus"
        for panel in dashboard["dashboard"]["panels"]:
            for target in panel.get("targets", []):
                result = get_json(grafana, datasource + query(target["expr"].replace("$__rate_interval", "1m")), auth)
                assert result["status"] == "success", panel["title"]
                if panel["title"] in ("Error rate (5xx)", "Cache hit ratio"):
                    defaults = panel["fieldConfig"]["defaults"]
                    assert (defaults["unit"], defaults["min"], defaults["max"]) == ("percent", 0, 100)
                if panel["title"] == "Cache hit ratio":
                    values = [float(series["value"][1]) for series in result["data"]["result"]]
                    assert len(values) == 1 and abs(values[0] - 50) < 0.1, values
        dataset = get_json(grafana, datasource + query('up{job="gateforge"}'), auth)
        assert any(float(series["value"][1]) == 1 for series in dataset["data"]["result"])
        print("Monitoring smoke passed: protected scrape, eight Grafana panels, and 50% from two hits and two misses")
    finally:
        compose("down", "--volumes", "--remove-orphans", check=False)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gateforge-monitoring-") as directory:
        main(directory)
