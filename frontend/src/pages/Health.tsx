import type { Snapshot } from "../api/source";
import { Circuit, Health } from "../components/badges";
import { Gate } from "../components/Gate";
import { Card, Empty, Stat, StatGrid, Status, Table } from "../components/ui";
import { count } from "../lib/format";

function Body({ snapshot }: { snapshot: Snapshot }) {
  const { services, metrics } = snapshot;
  const instances = services.flatMap((service) => service.upstreams.map((upstream) => ({ service: service.service, ...upstream })));
  if (!instances.length) return <Empty title="No upstream instances configured" />;
  const failovers = Object.entries(metrics.failovers);

  return (
    <>
      <StatGrid>
        <Stat label="Healthy instances" value={`${instances.filter((item) => item.healthy).length} / ${instances.length}`} />
        <Stat label="Routable now" value={`${instances.filter((item) => item.routable).length} / ${instances.length}`}
          note="Healthy and the circuit allows traffic" />
        <Stat label="Open circuits" value={instances.filter((item) => item.circuit === "open").length} />
        <Stat label="Failed attempts" value={count(instances.reduce((sum, item) => sum + item.request_failures, 0))} />
      </StatGrid>

      <Card title="Instances" note="Health comes from probes and traffic; the circuit only from traffic. Both must allow a request.">
        <Table caption="Upstream instances"
          head={["Service", "Instance", "Health", "Circuit", "Routable", "Active", "Attempts", "Failures", "Probes passed / failed"]}>
          {instances.map((item) => {
            const probes = metrics.healthChecks[`${item.service}/${item.id}`];
            return (
              <tr key={`${item.service}/${item.id}`}>
                <td>{item.service}</td>
                <td className="whitespace-nowrap">{item.id}</td>
                <td><Health healthy={item.healthy} /></td>
                <td><Circuit state={item.circuit} /></td>
                <td><Status tone={item.routable ? "good" : "critical"}>{item.routable ? "Yes" : "No"}</Status></td>
                <td>{count(item.active_requests)}</td>
                <td>{count(item.request_attempts)}</td>
                <td>{count(item.request_failures)}</td>
                <td>{probes ? `${count(probes.success)} / ${count(probes.failure)}` : "—"}</td>
              </tr>
            );
          })}
        </Table>
        <p className="mt-3 text-xs text-muted">
          An instance without an active health check is always reported healthy and shows no probes. An open circuit whose
          recovery time has passed shows as open but routable: the next request is its trial.
        </p>
      </Card>

      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Circuit changes" note="Since this worker started">
          {metrics.transitions.length ? (
            <Table caption="Circuit transitions" head={["Service", "Instance", "Change", "Times"]}>
              {metrics.transitions.map((item) => (
                <tr key={`${item.service}/${item.upstream}/${item.from}/${item.to}`}>
                  <td>{item.service}</td>
                  <td className="whitespace-nowrap">{item.upstream}</td>
                  <td>{item.from.replace("_", "-")} to {item.to.replace("_", "-")}</td>
                  <td>{count(item.count)}</td>
                </tr>
              ))}
            </Table>
          ) : <p className="text-sm text-muted">No circuit has changed state.</p>}
        </Card>
        <Card title="Failover" note="A second instance tried after a connection failure">
          {failovers.length ? (
            <Table caption="Failover attempts" head={["Service", "Attempted", "Succeeded", "Failed"]}>
              {failovers.map(([service, item]) => (
                <tr key={service}>
                  <td>{service}</td>
                  <td>{count(item.attempted)}</td>
                  <td>{count(item.succeeded)}</td>
                  <td>{count(item.failed)}</td>
                </tr>
              ))}
            </Table>
          ) : <p className="text-sm text-muted">No failover has been needed.</p>}
        </Card>
      </div>
    </>
  );
}

export function UpstreamHealth() {
  return <Gate>{(snapshot) => <Body snapshot={snapshot} />}</Gate>;
}
