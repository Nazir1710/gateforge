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
    expect([...summary.latency.keys()]).toEqual(["demo"]);
    expect(summary.latency.get("demo")).toEqual({ bounds: [0.005, 0.01, 0.025, Infinity], counts: [2, 4, 2, 2], count: 10, sum: 1.5 });
  });

  it("collects probes, transitions and failovers", () => {
    expect(summary.healthChecks.get("demo/backend-1")).toEqual({ success: 7, failure: 2 });
    expect(summary.transitions).toEqual([{ service: "demo", upstream: "backend-1", from: "closed", to: "open", count: 1 }]);
    expect(summary.failovers.get("demo")).toEqual({ attempted: 3, succeeded: 0, failed: 0 });
  });
});

// Valid gateway service names that are also inherited properties of a plain object.
const INHERITED = ["constructor", "__proto__", "prototype", "toString", "valueOf", "hasOwnProperty"];

describe("service names that shadow object properties", () => {
  const read = (service: string) => summarizeMetrics([
    bucket(service, "0.005", 2), bucket(service, "+Inf", 3),
    `gateforge_http_request_duration_seconds_sum{service="${service}"} 0.5`,
    `gateforge_health_checks_total{service="${service}",upstream="backend-1",result="success"} 4`,
    `gateforge_failover_total{service="${service}",result="attempted"} 7`,
  ].join("\n"));

  it.each(INHERITED)("aggregates %s like any other name", (service) => {
    const summary = read(service);
    expect(summary.latency.get(service)).toEqual({ bounds: [0.005, Infinity], counts: [2, 1], count: 3, sum: 0.5 });
    expect(summary.healthChecks.get(`${service}/backend-1`)).toEqual({ success: 4, failure: 0 });
    expect(summary.failovers.get(service)).toEqual({ attempted: 7, succeeded: 0, failed: 0 });
    for (const shared of [Object, Object.prototype]) expect(shared).not.toHaveProperty("attempted");
  });

  it.each(INHERITED)("finds nothing for %s when it has had no traffic", (service) => {
    const summary = summarizeMetrics("");
    expect(summary.latency.get(service)).toBeUndefined();
    expect(summary.failovers.get(service)).toBeUndefined();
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
