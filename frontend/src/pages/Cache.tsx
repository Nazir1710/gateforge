import { useState } from "react";

import { ApiError } from "../api/client";
import type { Snapshot } from "../api/source";
import { ChartCard } from "../components/charts";
import { Dialog } from "../components/Dialog";
import { Gate } from "../components/Gate";
import { Button, Card, Empty, ErrorNote, Stat, StatGrid, Status, Table } from "../components/ui";
import { count, hitRatio } from "../lib/format";
import { useDashboard } from "../state/context";

type Outcome = { ok: boolean; message: string } | null;

function Body({ snapshot }: { snapshot: Snapshot }) {
  const { source, refresh, mode } = useDashboard();
  const [confirming, setConfirming] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const [outcome, setOutcome] = useState<Outcome>(null);
  const cached = snapshot.services.flatMap((service) => (service.cache ? [{ name: service.service, cache: service.cache }] : []));
  if (!cached.length) {
    return (
      <Empty title="No service has caching enabled">
        Add a cache entry to a service in GATEFORGE_UPSTREAMS and restart the gateway.
      </Empty>
    );
  }
  const total = snapshot.overview.cache;

  const invalidate = async (name: string) => {
    setWorking(true);
    try {
      await source.invalidate(name);
      setOutcome({ ok: true, message: mode === "demo" ? `Simulated: cleared the sample cache of ${name}.` : `Cleared the cache of ${name}.` });
      refresh();
    } catch (error) {
      setOutcome({ ok: false, message: error instanceof ApiError ? error.message : "The cache could not be cleared" });
    }
    setWorking(false);
    setConfirming(null);
  };

  return (
    <>
      <StatGrid>
        <Stat label="Hit ratio" value={hitRatio(total)} note="Hits over hits and misses" />
        <Stat label="Hits" value={count(total.hits)} />
        <Stat label="Misses" value={count(total.misses)} note={`${count(total.coalesced)} of them answered by coalescing`} />
        <Stat label="Store errors" value={count(total.errors)} />
      </StatGrid>

      {outcome && (outcome.ok
        ? <p role="status" className="text-sm"><Status tone="good">{outcome.message}</Status></p>
        : <ErrorNote title="Invalidation failed">{outcome.message}</ErrorNote>)}

      <Card title="Cached services" note="Counters are per worker and start at zero when it starts">
        <Table caption="Cache statistics by service"
          head={["Service", "Hit ratio", "Hits", "Misses", "Bypassed", "Stored", "Coalesced", "Errors", "Action"]}>
          {cached.map(({ name, cache }) => (
            <tr key={name}>
              <td>{name}</td>
              <td>{hitRatio(cache)}</td>
              <td>{count(cache.hits)}</td>
              <td>{count(cache.misses)}</td>
              <td>{count(cache.bypasses)}</td>
              <td>{count(cache.stores)}</td>
              <td>{count(cache.coalesced)}</td>
              <td>{count(cache.errors)}</td>
              <td><Button variant="danger" onClick={() => { setOutcome(null); setConfirming(name); }}>Invalidate</Button></td>
            </tr>
          ))}
        </Table>
      </Card>

      <ChartCard title="Lookups by service" note="Since this worker started"
        data={cached.map(({ name, cache }) => ({ name, hits: cache.hits, misses: cache.misses, bypasses: cache.bypasses }))}
        category={{ key: "name", label: "Service" }}
        series={[
          { key: "hits", label: "Hits", color: "var(--series-1)" },
          { key: "misses", label: "Misses", color: "var(--series-2)" },
          { key: "bypasses", label: "Bypassed", color: "var(--series-3)" },
        ]} />

      {confirming && (
        <Dialog title={`Clear the cache of ${confirming}?`} onClose={() => setConfirming(null)}>
          <p className="text-sm text-muted">
            Every entry of this service is dropped, for all clients, so the next reads go to the upstream. With the
            in-memory cache this reaches only the worker that handles the call.
          </p>
          <div className="mt-4 flex justify-end gap-2">
            <Button onClick={() => setConfirming(null)}>Cancel</Button>
            <Button variant="danger" disabled={working} onClick={() => void invalidate(confirming)}>
              {working ? "Clearing…" : "Clear cache"}
            </Button>
          </div>
        </Dialog>
      )}
    </>
  );
}

export function Cache() {
  return <Gate>{(snapshot) => <Body snapshot={snapshot} />}</Gate>;
}
