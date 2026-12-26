import type { ProxyResult } from "../api/source";
import { duration } from "../lib/format";
import { Status, Table } from "./ui";

export const header = (result: ProxyResult, name: string) =>
  result.headers.find(([key]) => key.toLowerCase() === name)?.[1];

export function ResultStatus({ result }: { result: ProxyResult }) {
  if (result.status === 0) return <Status tone="warning">Redirect, not followed</Status>;
  const tone = result.status < 300 ? "good" : result.status === 429 || result.status < 500 ? "warning" : "critical";
  return <Status tone={tone}>{result.status}</Status>;
}

function formatted(body: string): string {
  try {
    return JSON.stringify(JSON.parse(body), null, 2);
  } catch {
    return body;
  }
}

/** What each gateway behaviour looks like in this reply. */
function explain(result: ProxyResult): string | null {
  const cache = header(result, "x-gateforge-cache");
  if (result.status === 429) return `Rate limited. Retry after ${header(result, "retry-after") ?? "a moment"} s.`;
  if (result.status === 401) return "The gateway did not accept the proxy key.";
  if (result.status === 403) return "This proxy key may not call that service.";
  if (cache === "HIT") return `Answered from the cache, ${header(result, "age") ?? "0"} s old. No upstream was asked.`;
  if (cache === "MISS") return "Not in the cache. The upstream answered; send it again to see whether it was stored.";
  if (cache === "BYPASS") return "The cache took no part in this request.";
  return null;
}

export function ResultView({ result }: { result: ProxyResult }) {
  const note = explain(result);
  const facts = [
    ["Status", <ResultStatus result={result} />],
    ["Latency", result.simulated ? "Simulated" : duration(result.durationMs / 1000)],
    ["Cache", header(result, "x-gateforge-cache") ?? "—"],
    ["Quota left", header(result, "x-ratelimit-remaining") === undefined ? "—"
      : `${header(result, "x-ratelimit-remaining")} of ${header(result, "x-ratelimit-limit")}`],
  ] as const;
  return (
    <div className="space-y-3">
      {result.simulated && (
        <p className="rounded-md border border-warning px-3 py-2 text-sm">
          <Status tone="warning">Simulated response. No request was sent.</Status>
        </p>
      )}
      <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt className="text-xs text-muted">{label}</dt>
            <dd className="text-sm font-medium">{value}</dd>
          </div>
        ))}
      </dl>
      {note && <p className="text-sm" role="status">{note}</p>}
      <div>
        <h3 className="mb-1 text-xs font-semibold text-muted">Response headers</h3>
        <Table caption="Response headers" head={["Name", "Value"]}>
          {result.headers.map(([name, value]) => (
            <tr key={name}>
              <td className="whitespace-nowrap">{name}</td>
              <td className="break-all">{value}</td>
            </tr>
          ))}
        </Table>
      </div>
      <div>
        <h3 className="mb-1 text-xs font-semibold text-muted">Body{result.truncated ? " (truncated)" : ""}</h3>
        <pre tabIndex={0} className="max-h-96 overflow-auto rounded-md border border-line bg-page p-3 text-xs break-words whitespace-pre-wrap">
          {result.body ? formatted(result.body) : "(empty)"}
        </pre>
      </div>
    </div>
  );
}
