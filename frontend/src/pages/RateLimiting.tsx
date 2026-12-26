import { useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import type { Snapshot } from "../api/source";
import { ChartCard } from "../components/charts";
import { Gate } from "../components/Gate";
import { header } from "../components/ResultView";
import { Button, Card, ErrorNote, Field, Stat, StatGrid, Status } from "../components/ui";
import { DEMO_SERVICES } from "../demo/source";
import { count } from "../lib/format";
import { pathError, serviceError } from "../lib/validate";
import { useDashboard } from "../state/context";

const MAX_BURST = 40;
const STOP_AFTER_REJECTIONS = 3;

interface Attempt {
  status: number;
  remaining: string;
  retryAfter: string | undefined;
}

function Burst() {
  const { mode, keys, send, refresh, openConnection } = useDashboard();
  const demo = mode === "demo";
  const [service, setService] = useState<string>(demo ? "orders" : "demo");
  const [path, setPath] = useState("echo");
  const [size, setSize] = useState(25);
  const [attempts, setAttempts] = useState<Attempt[]>([]);
  const [running, setRunning] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  if (!demo && !keys.proxy) {
    return (
      <Card title="Trigger a 429">
        <p className="mb-3 text-sm text-muted">This needs a proxy key, since it spends that client's quota.</p>
        <Button variant="primary" onClick={openConnection}>Enter keys</Button>
      </Card>
    );
  }

  const invalid = serviceError(service) ?? pathError(path)
    ?? (Number.isInteger(size) && size >= 1 && size <= MAX_BURST ? null : `Send between 1 and ${MAX_BURST} requests`);

  const run = async () => {
    const abort = new AbortController();
    controller.current = abort;
    setRunning(true);
    setFailure(null);
    setAttempts([]);
    let rejected = 0;
    try {
      // One at a time: this demonstrates the quota, not the gateway's capacity.
      for (let index = 0; index < size && rejected < STOP_AFTER_REJECTIONS && !abort.signal.aborted; index++) {
        const result = await send({ service, path, method: "GET", query: "", headers: [], body: "" }, abort.signal);
        const attempt = {
          status: result.status,
          remaining: header(result, "x-ratelimit-remaining") ?? "—",
          retryAfter: header(result, "retry-after"),
        };
        setAttempts((previous) => [...previous, attempt]);
        if (result.status === 429) rejected += 1;
        // A rejected key or unknown service will not change by repeating it.
        else if ([401, 403, 404].includes(result.status)) break;
      }
    } catch (error) {
      if (!abort.signal.aborted) setFailure(error instanceof ApiError ? error.message : "The requests could not be sent");
    }
    setRunning(false);
    refresh();
  };

  const rejected = attempts.filter((item) => item.status === 429);
  const firstRejection = attempts.findIndex((item) => item.status === 429);
  return (
    <Card title="Trigger a 429"
      note={`Sends GET requests one after another and stops after ${STOP_AFTER_REJECTIONS} rejections. It spends ${demo ? "the simulated" : "your key's"} quota.`}>
      <form className="grid items-start gap-3 sm:grid-cols-[1fr_1fr_8rem]"
        onSubmit={(event) => { event.preventDefault(); if (!invalid && !running) void run(); }}>
        <Field label="Service">
          {demo ? (
            <select value={service} onChange={(event) => setService(event.target.value)}>
              {DEMO_SERVICES.map((name) => <option key={name}>{name}</option>)}
            </select>
          ) : <input value={service} spellCheck={false} onChange={(event) => setService(event.target.value)} />}
        </Field>
        <Field label="Path">
          <input value={path} spellCheck={false} onChange={(event) => setPath(event.target.value)} />
        </Field>
        <Field label="Requests">
          <input type="number" min={1} max={MAX_BURST} value={size} onChange={(event) => setSize(Number(event.target.value))} />
        </Field>
        <div className="flex flex-wrap items-center gap-2 sm:col-span-3">
          <Button variant="primary" type="submit" disabled={!!invalid || running}>{running ? "Sending…" : "Send burst"}</Button>
          {running && <Button onClick={() => { controller.current?.abort(); setRunning(false); }}>Stop</Button>}
          {invalid && <span role="alert" className="text-xs text-critical">{invalid}</span>}
        </div>
      </form>
      {failure && <div className="mt-3"><ErrorNote title="Burst stopped">{failure}</ErrorNote></div>}
      {attempts.length > 0 && (
        <div className="mt-4">
          <p role="status" className="mb-2 text-sm">
            {count(attempts.length)} sent, {count(rejected.length)} rejected with 429.{" "}
            {firstRejection >= 0
              ? `The first rejection was request ${firstRejection + 1}; retry after ${rejected[0]?.retryAfter ?? "?"} s.`
              : !running && "No 429 this time, so the quota covered the burst."}
          </p>
          <ol className="flex flex-wrap gap-1.5" aria-label="Status of each request">
            {attempts.map((attempt, index) => (
              <li key={index} title={`Request ${index + 1}: quota left ${attempt.remaining}`}
                className="rounded-md border border-line px-1.5 py-0.5 text-xs tabular-nums">
                <Status tone={attempt.status === 429 ? "warning" : attempt.status < 400 ? "good" : "critical"}>
                  {attempt.status}
                </Status>
              </li>
            ))}
          </ol>
        </div>
      )}
    </Card>
  );
}

function Decisions({ snapshot }: { snapshot: Snapshot }) {
  const { rate_limit: total } = snapshot.overview;
  return (
    <>
      <StatGrid>
        <Stat label="Allowed" value={count(total.allowed)} />
        <Stat label="Rejected (429)" value={count(total.rejected)} />
        <Stat label="Store unavailable (503)" value={count(total.unavailable)} />
        <Stat label="Decisions" value={count(total.allowed + total.rejected + total.unavailable)} note="Since this worker started" />
      </StatGrid>
      <ChartCard stacked title="Decisions by service" note="Since this worker started"
        data={snapshot.services.map((service) => ({ name: service.service, ...service.rate_limit }))}
        category={{ key: "name", label: "Service" }}
        series={[
          { key: "allowed", label: "Allowed", color: "var(--series-1)" },
          { key: "rejected", label: "Rejected", color: "var(--series-2)" },
          { key: "unavailable", label: "Store unavailable", color: "var(--series-3)" },
        ]} />
    </>
  );
}

export function RateLimiting() {
  const { sent } = useDashboard();
  const latest = sent.find((item) => header(item.result, "x-ratelimit-limit") !== undefined)?.result;
  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        <Burst />
        <Card title="Available quota" note="From the latest reply to this tab. The gateway has no endpoint that lists quotas.">
          {latest ? (
            <dl className="grid grid-cols-3 gap-3">
              {([["Remaining", "x-ratelimit-remaining"], ["Capacity", "x-ratelimit-limit"], ["Full in (s)", "x-ratelimit-reset"]] as const)
                .map(([label, name]) => (
                  <div key={name}>
                    <dt className="text-xs text-muted">{label}</dt>
                    <dd className="text-2xl font-semibold">{header(latest, name)}</dd>
                  </div>
                ))}
            </dl>
          ) : <p className="text-sm text-muted">Send a request to read your client's quota.</p>}
          <p className="mt-3 text-xs text-muted">
            Tokens refill continuously, so the real figure is higher by now. Every admitted request costs one, including
            cache hits. Admin and metrics calls are not limited.
          </p>
        </Card>
      </div>

      <Gate>{(snapshot) => <Decisions snapshot={snapshot} />}</Gate>

      <Card title="Memory or Redis"
        note="Set by GATEFORGE_RATE_LIMIT_BACKEND. The API does not report which one is in use.">
        <div className="grid gap-4 text-sm sm:grid-cols-2">
          <div>
            <h3 className="font-medium">In memory (default)</h3>
            <p className="mt-1 text-muted">
              Buckets live in each process. Nothing else to run, but N workers or replicas allow about N times the limit,
              and a restart refills every bucket.
            </p>
          </div>
          <div>
            <h3 className="font-medium">Redis</h3>
            <p className="mt-1 text-muted">
              Buckets are shared and updated atomically by a Lua script. If Redis cannot answer, the gateway fails closed
              with 503 rather than forwarding an unmetered request.
            </p>
          </div>
        </div>
      </Card>
    </div>
  );
}
