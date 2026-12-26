/** Read the parts of GateForge's Prometheus exposition that the JSON analytics do not have. */

export interface Sample {
  name: string;
  labels: Record<string, string>;
  value: number;
}

export interface Histogram {
  /** Upper bounds in seconds, ending with Infinity. */
  bounds: number[];
  /** Observations per bucket, not cumulative. */
  counts: number[];
  count: number;
  sum: number;
}

export interface Transition {
  service: string;
  upstream: string;
  from: string;
  to: string;
  count: number;
}

export interface MetricsSummary {
  /** Proxied request durations by service. */
  latency: Record<string, Histogram>;
  /** Keyed by `service/upstream`. */
  healthChecks: Record<string, { success: number; failure: number }>;
  transitions: Transition[];
  failovers: Record<string, { attempted: number; succeeded: number; failed: number }>;
}

const LINE = /^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+(\S+)\s*$/;
const LABEL = /([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"/g;

export function parseSamples(text: string): Sample[] {
  const samples: Sample[] = [];
  for (const line of text.split("\n")) {
    if (!line || line.startsWith("#")) continue;
    const match = LINE.exec(line);
    if (!match) continue;
    const [, name = "", rawLabels = "", rawValue = ""] = match;
    const value = rawValue === "+Inf" ? Infinity : Number(rawValue);
    if (Number.isNaN(value)) continue;
    const labels: Record<string, string> = {};
    for (const [, key = "", escaped = ""] of rawLabels.matchAll(LABEL)) {
      labels[key] = escaped.replace(/\\(.)/g, (_, char: string) => (char === "n" ? "\n" : char));
    }
    samples.push({ name, labels, value });
  }
  return samples;
}

export function summarizeMetrics(text: string): MetricsSummary {
  const summary: MetricsSummary = { latency: {}, healthChecks: {}, transitions: [], failovers: {} };
  const cumulative: Record<string, [number, number][]> = {};
  const sums: Record<string, number> = {};

  for (const { name, labels, value } of parseSamples(text)) {
    // An empty service is traffic outside the proxy routes, such as this dashboard's own calls.
    const service = labels.service ?? "";
    if (!service) continue;
    if (name === "gateforge_http_request_duration_seconds_bucket") {
      const bound = labels.le === "+Inf" ? Infinity : Number(labels.le);
      (cumulative[service] ??= []).push([bound, value]);
    } else if (name === "gateforge_http_request_duration_seconds_sum") {
      sums[service] = value;
    } else if (name === "gateforge_health_checks_total") {
      const entry = (summary.healthChecks[`${service}/${labels.upstream}`] ??= { success: 0, failure: 0 });
      if (labels.result === "success" || labels.result === "failure") entry[labels.result] = value;
    } else if (name === "gateforge_circuit_transitions_total") {
      summary.transitions.push({
        service, upstream: labels.upstream ?? "", from: labels.from_state ?? "", to: labels.to_state ?? "", count: value,
      });
    } else if (name === "gateforge_failover_total") {
      const entry = (summary.failovers[service] ??= { attempted: 0, succeeded: 0, failed: 0 });
      const result = labels.result;
      if (result === "attempted" || result === "succeeded" || result === "failed") entry[result] = value;
    }
  }

  for (const [service, buckets] of Object.entries(cumulative)) {
    buckets.sort((a, b) => a[0] - b[0]);
    summary.latency[service] = {
      bounds: buckets.map(([bound]) => bound),
      counts: buckets.map(([, total], index) => total - (buckets[index - 1]?.[1] ?? 0)),
      count: buckets.at(-1)?.[1] ?? 0,
      sum: sums[service] ?? 0,
    };
  }
  return summary;
}

export function mergeHistograms(histograms: Histogram[]): Histogram | null {
  const [first, ...rest] = histograms;
  if (!first) return null;
  return rest.reduce<Histogram>(
    (total, next) => ({
      bounds: total.bounds,
      counts: total.counts.map((count, index) => count + (next.counts[index] ?? 0)),
      count: total.count + next.count,
      sum: total.sum + next.sum,
    }),
    first,
  );
}

/**
 * Estimate a quantile by linear interpolation inside its bucket, as Prometheus does.
 * Above the last finite bound the answer is that bound, flagged as a lower limit.
 */
export function quantile(histogram: Histogram | null, q: number): { seconds: number; atLeast: boolean } | null {
  if (!histogram || histogram.count === 0) return null;
  const rank = q * histogram.count;
  let below = 0;
  for (const [index, count] of histogram.counts.entries()) {
    const upper = histogram.bounds[index] ?? Infinity;
    if (below + count >= rank && count > 0) {
      const lower = histogram.bounds[index - 1] ?? 0;
      if (!Number.isFinite(upper)) return { seconds: lower, atLeast: true };
      return { seconds: lower + ((upper - lower) * (rank - below)) / count, atLeast: false };
    }
    below += count;
  }
  return null;
}
