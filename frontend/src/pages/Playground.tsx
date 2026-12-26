import { useEffect, useRef, useState } from "react";

import { ApiError } from "../api/client";
import { METHODS, type Method, type ProxyRequest, type ProxyResult } from "../api/source";
import { header, ResultStatus, ResultView } from "../components/ResultView";
import { Button, Card, Empty, ErrorNote, Field, Table } from "../components/ui";
import { DEMO_METHODS, DEMO_SERVICES } from "../demo/source";
import { duration } from "../lib/format";
import { MAX_BODY_CHARS, parseHeaders, pathError, serviceError } from "../lib/validate";
import { useDashboard } from "../state/context";

interface Preset extends Partial<ProxyRequest> {
  label: string;
  service: string;
  headerText?: string;
}

const LIVE_PRESETS: Preset[] = [
  { label: "Echo", service: "demo", path: "echo", query: "message=hello" },
  { label: "Cached read", service: "catalog", path: "echo" },
  { label: "Write (clears cache)", service: "catalog", method: "POST", path: "echo", body: '{"name":"example"}' },
  { label: "Failing instance", service: "resilient", path: "flaky" },
];
const DEMO_PRESETS: Preset[] = [
  { label: "Cached read", service: "catalog", path: "echo" },
  { label: "Write (clears cache)", service: "catalog", method: "POST", path: "echo", body: '{"name":"example"}' },
  { label: "Uncached read", service: "orders", path: "echo" },
];

export function Playground() {
  const { mode, keys, snapshot, sent, send, openConnection } = useDashboard();
  const demo = mode === "demo";
  const [service, setService] = useState<string>(demo ? "catalog" : "demo");
  const [method, setMethod] = useState<Method>("GET");
  const [path, setPath] = useState("echo");
  const [query, setQuery] = useState("");
  const [headerText, setHeaderText] = useState("");
  const [body, setBody] = useState("");
  const [result, setResult] = useState<ProxyResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);

  if (!demo && !keys.proxy) {
    return (
      <Empty title="Proxy key needed">
        <p>Requests are sent with a key that may call the service, exactly as any other client would.</p>
        <Button variant="primary" className="mt-3" onClick={openConnection}>Enter keys</Button>
      </Empty>
    );
  }

  const methods: readonly Method[] = demo ? DEMO_METHODS : METHODS;
  const bodyAllowed = method !== "GET" && method !== "HEAD";
  const parsed = parseHeaders(headerText);
  const errors = {
    service: serviceError(service),
    path: pathError(path),
    headers: parsed.error,
    body: bodyAllowed && body.length > MAX_BODY_CHARS ? "Keep the body under 64 KiB" : null,
  };
  const valid = Object.values(errors).every((error) => !error);
  const known = demo ? [...DEMO_SERVICES] : (snapshot?.services.map((item) => item.service) ?? []);

  const apply = (preset: Preset) => {
    setService(preset.service);
    setMethod(preset.method ?? "GET");
    setPath(preset.path ?? "");
    setQuery(preset.query ?? "");
    setHeaderText(preset.headerText ?? "");
    setBody(preset.body ?? "");
  };

  const submit = async () => {
    if (!valid || sending) return;
    controller.current = new AbortController();
    setSending(true);
    setFailure(null);
    try {
      setResult(await send(
        { service, method, path, query, headers: parsed.headers, body: bodyAllowed ? body : "" },
        controller.current.signal,
      ));
    } catch (error) {
      if (controller.current.signal.aborted) return;
      setResult(null);
      setFailure(error instanceof ApiError ? error.message : "The request could not be sent");
    }
    setSending(false);
  };

  return (
    <div className="space-y-4">
      <div className="grid gap-4 xl:grid-cols-2">
        <Card title="Request" note={demo ? "Simulated in your browser. Sample services only."
          : "Sent through the gateway to a configured service. Other destinations cannot be entered."}>
          <div className="mb-3 flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted">{demo ? "Examples" : "Examples for the Compose sample"}</span>
            {(demo ? DEMO_PRESETS : LIVE_PRESETS).map((preset) => (
              <Button key={preset.label} onClick={() => apply(preset)}>{preset.label}</Button>
            ))}
          </div>
          <form className="space-y-3" onSubmit={(event) => { event.preventDefault(); void submit(); }}>
            <div className="grid gap-3 sm:grid-cols-[8rem_1fr]">
              <Field label="Method">
                <select value={method} onChange={(event) => setMethod(event.target.value as Method)}>
                  {methods.map((name) => <option key={name}>{name}</option>)}
                </select>
              </Field>
              <Field label="Service" error={errors.service}>
                {demo ? (
                  <select value={service} onChange={(event) => setService(event.target.value)}>
                    {DEMO_SERVICES.map((name) => <option key={name}>{name}</option>)}
                  </select>
                ) : (
                  <>
                    <input list="services" value={service} spellCheck={false}
                      onChange={(event) => setService(event.target.value)} />
                    <datalist id="services">{known.map((name) => <option key={name} value={name} />)}</datalist>
                  </>
                )}
              </Field>
            </div>
            <Field label="Path" error={errors.path} hint={`Goes to /proxy/${service || "…"}/${path}`}>
              <input value={path} spellCheck={false} onChange={(event) => setPath(event.target.value)} />
            </Field>
            <Field label="Query" hint="For example a=1&b=2">
              <input value={query} spellCheck={false} onChange={(event) => setQuery(event.target.value)} />
            </Field>
            <Field label="Headers" error={errors.headers} hint='One per line, as "Name: value"'>
              <textarea rows={2} value={headerText} spellCheck={false}
                onChange={(event) => setHeaderText(event.target.value)} />
            </Field>
            <Field label="Body" error={errors.body}
              hint={bodyAllowed ? "Sent as JSON unless you set Content-Type" : `${method} sends no body`}>
              <textarea rows={4} value={bodyAllowed ? body : ""} disabled={!bodyAllowed} spellCheck={false}
                onChange={(event) => setBody(event.target.value)} />
            </Field>
            <Button variant="primary" type="submit" disabled={!valid || sending}>
              {sending ? "Sending…" : "Send request"}
            </Button>
          </form>
          {!demo && (
            <p className="mt-3 text-xs text-muted">
              The dashboard adds X-API-Key, plus Cache-Control: max-age=86400 and Pragma so the browser does not tell the
              gateway to skip its cache. Your own Cache-Control header replaces it; try no-cache.
            </p>
          )}
        </Card>

        <Card title="Response" note={demo ? "Simulated" : "What the gateway returned"}>
          {failure ? <ErrorNote title="Request failed">{failure}</ErrorNote>
            : result ? <ResultView result={result} />
              : <p className="py-8 text-center text-sm text-muted">Send a request to see the reply.</p>}
        </Card>
      </div>

      <Card title="Recent requests" note="This tab only. Repeat a cached read to see MISS become HIT.">
        {sent.length ? (
          <Table caption="Recent requests" head={["Time", "Request", "Status", "Latency", "Cache", "Quota left"]}>
            {sent.map(({ id, at, request, result: reply }) => (
              <tr key={id}>
                <td className="whitespace-nowrap">{new Date(at).toLocaleTimeString([], { hour12: false })}</td>
                <td className="break-all">{request.method} /{request.service}/{request.path}</td>
                <td><ResultStatus result={reply} /></td>
                <td>{reply.simulated ? "Simulated" : duration(reply.durationMs / 1000)}</td>
                <td>{header(reply, "x-gateforge-cache") ?? "—"}</td>
                <td>{header(reply, "x-ratelimit-remaining") ?? "—"}</td>
              </tr>
            ))}
          </Table>
        ) : <p className="text-sm text-muted">Nothing sent yet.</p>}
      </Card>
    </div>
  );
}
