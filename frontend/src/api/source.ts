import type { MetricsSummary } from "./prometheus";
import type { Overview, ServiceSnapshot } from "./types";

export const METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"] as const;
export type Method = (typeof METHODS)[number];

export interface Snapshot {
  overview: Overview;
  services: ServiceSnapshot[];
  metrics: MetricsSummary;
  fetchedAt: number;
}

export interface ProxyRequest {
  service: string;
  method: Method;
  path: string;
  query: string;
  headers: [string, string][];
  body: string;
}

export interface ProxyResult {
  /** 0 when the gateway answered with a redirect, which is not followed. */
  status: number;
  durationMs: number;
  headers: [string, string][];
  body: string;
  truncated: boolean;
  /** True when nothing was sent anywhere. */
  simulated: boolean;
}

/** Where the pages get their data: a running gateway, or the labelled sample. */
export interface GatewaySource {
  readonly mode: "live" | "demo";
  snapshot(signal: AbortSignal): Promise<Snapshot>;
  send(request: ProxyRequest, signal: AbortSignal): Promise<ProxyResult>;
  invalidate(service: string): Promise<void>;
}
