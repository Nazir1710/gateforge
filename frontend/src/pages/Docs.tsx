import { Card, Table } from "../components/ui";
import { useDashboard } from "../state/context";

const FLOW = [
  ["Authenticate", "The X-API-Key is checked against stored hashes. 401 if it is not valid."],
  ["Authorize", "The key must list the service. 403 otherwise."],
  ["Meter", "One token is taken from the client's bucket. 429 when empty, 503 if the store is down."],
  ["Cache", "A fresh entry for this exact request is returned without asking an upstream."],
  ["Route", "An instance that is healthy and whose circuit allows traffic is chosen by the service's strategy."],
  ["Forward", "Bounded body, one shared deadline, and at most one safe retry after a failed connection."],
  ["Record", "Health, circuit, metrics and a structured log line are updated."],
] as const;

const PROVENANCE = [
  ["Overview, Services, Upstream health", "GET /admin/analytics/overview and /services, GET /metrics"],
  ["Latency", "Histogram buckets from GET /metrics, estimated in the browser"],
  ["Requests per refresh", "Differences between successive readings in this tab"],
  ["Playground, 429 demonstration", "Requests to /proxy/{service}/{path} with your proxy key"],
  ["Cache invalidation", "DELETE /admin/cache/{service}"],
] as const;

const Command = ({ children }: { children: string }) => (
  <pre tabIndex={0} className="mt-2 overflow-x-auto rounded-md border border-line bg-page p-3 text-xs">{children}</pre>
);

export function Docs() {
  const { mode } = useDashboard();
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      <Card title="How a request is handled">
        <ol className="space-y-2 text-sm">
          {FLOW.map(([step, detail], index) => (
            <li key={step} className="grid grid-cols-[1.5rem_1fr] gap-2">
              <span className="text-muted tabular-nums">{index + 1}</span>
              <span><span className="font-medium">{step}.</span> <span className="text-muted">{detail}</span></span>
            </li>
          ))}
        </ol>
      </Card>

      <Card title="Prometheus and Grafana">
        <p className="text-sm text-muted">
          Each worker exposes counters and a latency histogram at <code>/metrics</code>, for an administrator key or a
          scrape-only key. Prometheus collects them over time and Grafana draws the provisioned “GateForge Overview”
          dashboard. This page shows only current totals; use Grafana for history, rates and alerting.
        </p>
        <Command>{`python -m gateforge.keygen --client prometheus --metrics
# add the record to GATEFORGE_API_KEYS, write the key to
# monitoring/secrets/metrics-api-key, then
docker compose --profile monitoring up --build --wait`}</Command>
        <p className="mt-2 text-sm text-muted">Prometheus listens on 127.0.0.1:9090 and Grafana on 127.0.0.1:3000.</p>
      </Card>

      <Card title="API reference">
        {mode === "live" ? (
          <ul className="space-y-1 text-sm">
            <li><a href="/docs" target="_blank" rel="noreferrer">Swagger UI</a> on this gateway</li>
            <li><a href="/openapi.json" target="_blank" rel="noreferrer">OpenAPI schema</a></li>
          </ul>
        ) : (
          <p className="text-sm text-muted">
            A running gateway serves Swagger UI at <code>/docs</code> and its schema at <code>/openapi.json</code>. The
            sample data has no gateway behind it.
          </p>
        )}
      </Card>

      <Card title="Run it yourself">
        <p className="text-sm text-muted">From a checkout of the repository, start the gateway and sample upstreams:</p>
        <Command>{`cp .env.example .env
docker compose build
docker compose run --rm --no-deps gateway python -m gateforge.keygen \\
  --client ops --admin \\
  --service demo --service catalog --service resilient
# put the printed record into GATEFORGE_API_KEYS in .env
docker compose up --wait`}</Command>
        <p className="mt-3 text-sm text-muted">Then the dashboard, which forwards gateway paths to port 8000:</p>
        <Command>{`cd frontend
npm ci
npm run dev`}</Command>
      </Card>

      <div className="xl:col-span-2">
        <Card title="Where live figures come from" note="In sample data mode every figure on every page is invented">
          <Table caption="Data sources in live mode" head={["Feature", "Source"]}>
            {PROVENANCE.map(([feature, origin]) => (
              <tr key={feature}><td>{feature}</td><td className="text-muted">{origin}</td></tr>
            ))}
          </Table>
        </Card>
      </div>
    </div>
  );
}
