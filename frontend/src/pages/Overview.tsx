import { useEffect, useState } from "react";

import { getJson } from "../api/client";
import { mergeHistograms, quantile } from "../api/prometheus";
import type { Snapshot } from "../api/source";
import type { PublicHealth, ReadyReason, StatusClass } from "../api/types";
import { ServiceState } from "../components/badges";
import { ChartCard } from "../components/charts";
import { Gate } from "../components/Gate";
import { Card, Stat, StatGrid, Status, Table } from "../components/ui";
import { count, duration, hitRatio, latency, percent, uptime } from "../lib/format";
import { useDashboard } from "../state/context";
import { proxied } from "../state/DashboardProvider";

const REASONS: Record<ReadyReason, string> = {
  ready: "Ready",
  starting: "Still starting",
  no_services: "No services are configured",
  no_proxy_keys: "No live proxy key is configured",
  no_routable_service: "No service can route a request",
  rate_limiter_unavailable: "The rate limit store cannot be reached",
};

/** The only reading that needs no key: the public liveness check. */
function PublicStatus() {
  const [state, setState] = useState<PublicHealth | "down" | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    getJson<PublicHealth>("/health", { signal: controller.signal })
      .then((health) => setState(health.status === "ok" ? health : "down"))
      .catch(() => !controller.signal.aborted && setState("down"));
    return () => controller.abort();
  }, []);
  return (
    <Card title="Public liveness" note="GET /health, which needs no key">
      {state === null ? <p role="status" className="text-sm text-muted">Checking…</p>
        : state === "down" ? <Status tone="critical">No gateway is answering on this origin</Status>
          : <Status tone="good">Gateway is responding, version {state.version}</Status>}
    </Card>
  );
}

function Latency({ snapshot }: { snapshot: Snapshot }) {
  const merged = mergeHistograms(Object.values(snapshot.metrics.latency));
  const data = merged?.bounds.map((bound, index) => ({
    bound: Number.isFinite(bound) ? `≤${duration(bound)}` : "more",
    requests: merged.counts[index] ?? 0,
  })) ?? [];
  // Trailing empty buckets would squeeze the ones that hold requests.
  const last = data.reduce((found, row, index) => (row.requests > 0 ? index : found), 0);
  return (
    <ChartCard title="Proxied request duration" note="Requests per histogram bucket since this worker started"
      data={data.slice(0, last + 2)} category={{ key: "bound", label: "Duration" }}
      series={[{ key: "requests", label: "Requests", color: "var(--series-1)" }]} />
  );
}

function Body({ snapshot }: { snapshot: Snapshot }) {
  const { traffic, error } = useDashboard();
  const { overview, services, metrics } = snapshot;
  const total = proxied(snapshot);
  const merged = mergeHistograms(Object.values(metrics.latency));
  const classes: StatusClass[] = ["2xx", "3xx", "4xx", "5xx"];

  return (
    <>
      <StatGrid>
        {error ? (
          <Stat label="Gateway" value={<Status tone="warning">Unknown</Status>} note="The latest reading failed" />
        ) : (
          <Stat label="Gateway" value={<Status tone={overview.ready ? "good" : "critical"}>{overview.ready ? "Ready" : "Not ready"}</Status>}
            note={overview.ready ? `Version ${overview.version}` : REASONS[overview.reason]} />
        )}
        <Stat label="Uptime" value={uptime(overview.uptime_seconds)} note="This worker" />
        <Stat label="Proxied requests" value={count(total.completed)}
          note={`${count(overview.requests.completed)} HTTP requests in all, dashboard included`} />
        <Stat label="Server errors (5xx)" value={count(total.errors)} note={`${percent(total.errors, total.completed)} of proxied`} />
        <Stat label="Active requests" value={count(overview.active_requests)} note="Includes this page's own call" />
        <Stat label="Cache hit ratio" value={hitRatio(overview.cache)}
          note={`${count(overview.cache.hits)} hits, ${count(overview.cache.misses)} misses`} />
        <Stat label="Median latency" value={latency(quantile(merged, 0.5))} note="Estimated from buckets" />
        <Stat label="95th percentile latency" value={latency(quantile(merged, 0.95))} note="Estimated from buckets" />
      </StatGrid>

      <div className="grid gap-4 xl:grid-cols-2">
        {traffic.length > 1 ? (
          <ChartCard kind="line" title="Proxied requests per refresh" note="Observed since you opened this view"
            data={traffic.map((point) => ({
              time: new Date(point.time).toLocaleTimeString([], { hour12: false }),
              completed: point.completed, errors: point.errors,
            }))}
            category={{ key: "time", label: "Time" }}
            series={[
              { key: "completed", label: "Completed", color: "var(--series-1)" },
              { key: "errors", label: "Server errors", color: "var(--critical)" },
            ]} />
        ) : (
          <Card title="Proxied requests per refresh" note="The gateway keeps no history, so this builds while you watch">
            <p className="flex h-56 items-center justify-center text-sm text-muted">Collecting readings…</p>
          </Card>
        )}
        <ChartCard title="Proxied replies by status class" note="Since this worker started"
          data={classes.map((name) => ({
            name,
            replies: services.reduce((sum, service) => sum + service.requests.status_classes[name], 0),
          }))}
          category={{ key: "name", label: "Class" }}
          series={[{ key: "replies", label: "Replies", color: "var(--series-1)" }]} />
        <Latency snapshot={snapshot} />
        <Card title="Service health"
          note={`${overview.routable_service_count} of ${overview.service_count} services routable, ${overview.healthy_upstream_count} of ${overview.upstream_count} instances healthy`}>
          <Table caption="Service health summary" head={["Service", "State", "Healthy", "Open circuits"]}>
            {services.map((service) => (
              <tr key={service.service}>
                <td>{service.service}</td>
                <td><ServiceState service={service} /></td>
                <td>{service.upstreams.filter((item) => item.healthy).length} / {service.upstreams.length}</td>
                <td>{service.upstreams.filter((item) => item.circuit === "open").length}</td>
              </tr>
            ))}
          </Table>
        </Card>
      </div>
    </>
  );
}

export function Overview() {
  const { mode, keys } = useDashboard();
  return (
    <div className="space-y-4">
      {!__DEMO_ONLY__ && mode === "live" && !keys.admin && <PublicStatus />}
      <Gate>{(snapshot) => <Body snapshot={snapshot} />}</Gate>
    </div>
  );
}
