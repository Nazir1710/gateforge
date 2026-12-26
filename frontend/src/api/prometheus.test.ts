import { describe, expect, it } from "vitest";

import { mergeHistograms, parseSamples, quantile, summarizeMetrics } from "./prometheus";

const bucket = (service: string, le: string, value: number) =>
  `gateforge_http_request_duration_seconds_bucket{service="${service}",le="${le}"} ${value}`;

const EXPOSITION = [
  "# HELP gateforge_http_requests_total Completed HTTP requests.",
  bucket("demo", "0.005", 2), bucket("demo", "0.01", 6), bucket("demo", "0.025", 8), bucket("demo", "+Inf", 10),
  'gateforge_http_request_duration_seconds_count{service="demo"} 10',
  'gateforge_http_request_duration_seconds_sum{service="demo"} 1.5',
  // Traffic outside the proxy routes, including the dashboard itself.
  bucket("", "0.005", 500),
  'gateforge_health_checks_total{service="demo",upstream="backend-1",result="success"} 7',
  'gateforge_health_checks_total{service="demo",upstream="backend-1",result="failure"} 2',
  'gateforge_circuit_transitions_total{service="demo",upstream="backend-1",from_state="closed",to_state="open"} 1',
  'gateforge_failover_total{service="demo",result="attempted"} 3',
  "gateforge_http_active_requests 1",
  "not a sample line {",
].join("\n");

describe("parseSamples", () => {
  it("reads labels, escapes and unlabelled samples", () => {
    expect(parseSamples('m{a="x\\"y",b="1\\n2"} 4\nplain 7\n# comment')).toEqual([
      { name: "m", labels: { a: 'x"y', b: "1\n2" }, value: 4 },
      { name: "plain", labels: {}, value: 7 },
    ]);
  });
});

describe("summarizeMetrics", () => {
  const summary = summarizeMetrics(EXPOSITION);

  it("turns cumulative buckets into per-bucket counts and drops non-proxy traffic", () => {
    expect(Object.keys(summary.latency)).toEqual(["demo"]);
    expect(summary.latency.demo).toEqual({ bounds: [0.005, 0.01, 0.025, Infinity], counts: [2, 4, 2, 2], count: 10, sum: 1.5 });
  });

  it("collects probes, transitions and failovers", () => {
    expect(summary.healthChecks["demo/backend-1"]).toEqual({ success: 7, failure: 2 });
    expect(summary.transitions).toEqual([{ service: "demo", upstream: "backend-1", from: "closed", to: "open", count: 1 }]);
    expect(summary.failovers.demo).toEqual({ attempted: 3, succeeded: 0, failed: 0 });
  });
});

describe("quantile", () => {
  const histogram = { bounds: [0.1, 0.2, Infinity], counts: [50, 40, 10], count: 100, sum: 12 };

  it("interpolates within a bucket", () => {
    expect(quantile(histogram, 0.5)).toEqual({ seconds: 0.1, atLeast: false });
    expect(quantile(histogram, 0.7)?.seconds).toBeCloseTo(0.15);
  });

  it("reports only a lower limit beyond the last finite bound", () => {
    expect(quantile(histogram, 0.99)).toEqual({ seconds: 0.2, atLeast: true });
  });

  it("has no answer without observations", () => {
    expect(quantile(null, 0.5)).toBeNull();
    expect(quantile({ bounds: [1], counts: [0], count: 0, sum: 0 }, 0.5)).toBeNull();
    expect(mergeHistograms([])).toBeNull();
  });

  it("merges histograms bucket by bucket", () => {
    expect(mergeHistograms([histogram, histogram])).toMatchObject({ counts: [100, 80, 20], count: 200, sum: 24 });
  });
});
