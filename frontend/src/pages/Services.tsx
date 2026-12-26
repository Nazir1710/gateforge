import { quantile } from "../api/prometheus";
import type { Snapshot } from "../api/source";
import { Circuit, Health, ServiceState, STRATEGY_LABELS } from "../components/badges";
import { Gate } from "../components/Gate";
import { Card, Empty, Table } from "../components/ui";
import { count, hitRatio, latency } from "../lib/format";

function Body({ snapshot }: { snapshot: Snapshot }) {
  if (!snapshot.services.length) {
    return <Empty title="No services configured">Set GATEFORGE_UPSTREAMS and restart the gateway.</Empty>;
  }
  return (
    <div className="grid gap-4 xl:grid-cols-2">
      {snapshot.services.map((service) => {
        const histogram = snapshot.metrics.latency.get(service.service) ?? null;
        const facts: [string, string][] = [
          ["Requests", count(service.requests.completed)],
          ["5xx errors", count(service.requests.errors)],
          ["Quota allowed", count(service.rate_limit.allowed)],
          ["Quota rejected", count(service.rate_limit.rejected)],
          ["95th percentile", latency(quantile(histogram, 0.95))],
          ["Cache hit ratio", service.cache ? hitRatio(service.cache) : "Not cached"],
        ];
        return (
          <Card key={service.service} title={service.service} note={STRATEGY_LABELS[service.strategy]}
            actions={<span className="text-sm"><ServiceState service={service} /></span>}>
            <dl className="mb-3 grid grid-cols-2 gap-x-4 gap-y-2 sm:grid-cols-3">
              {facts.map(([label, value]) => (
                <div key={label}>
                  <dt className="text-xs text-muted">{label}</dt>
                  <dd className="text-sm font-medium tabular-nums">{value}</dd>
                </div>
              ))}
            </dl>
            <Table caption={`Instances of ${service.service}`} head={["Instance", "Health", "Circuit", "Attempts"]}>
              {service.upstreams.map((upstream) => (
                <tr key={upstream.id}>
                  <td>{upstream.id}</td>
                  <td><Health healthy={upstream.healthy} /></td>
                  <td><Circuit state={upstream.circuit} /></td>
                  <td>{count(upstream.request_attempts)}</td>
                </tr>
              ))}
            </Table>
          </Card>
        );
      })}
    </div>
  );
}

export function Services() {
  return (
    <>
      <p className="mb-4 max-w-prose text-sm text-muted">
        Services and instances come from the gateway's own configuration and are read-only here. Instances are numbered;
        their addresses are never sent to the browser.
      </p>
      <Gate>{(snapshot) => <Body snapshot={snapshot} />}</Gate>
    </>
  );
}
