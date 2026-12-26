import { ApiError, assertFromGateway, call, getVersioned } from "./client";
import { summarizeMetrics } from "./prometheus";
import type { GatewaySource, ProxyRequest, ProxyResult, Snapshot } from "./source";
import type { Overview, Services } from "./types";
import { proxyUrl } from "../lib/validate";

export interface Keys {
  admin: string;
  proxy: string;
}

const MAX_SHOWN = 100_000;

export class LiveSource implements GatewaySource {
  readonly mode = "live";
  private readonly keys: Keys;

  constructor(keys: Keys) {
    this.keys = keys;
  }

  private adminKey(): string {
    if (!this.keys.admin) throw new ApiError("unauthorized", "An administrator key is needed");
    return this.keys.admin;
  }

  async snapshot(signal: AbortSignal): Promise<Snapshot> {
    const options = { key: this.adminKey(), signal };
    // One request first: a bad key then fails once instead of three times.
    const overview = await getVersioned<Overview>("/admin/analytics/overview", options);
    const [services, metrics] = await Promise.all([
      getVersioned<Services>("/admin/analytics/services", options),
      call("/metrics", options).then((response) => response.text()),
    ]);
    return { overview, services: services.services, metrics: summarizeMetrics(metrics), fetchedAt: Date.now() };
  }

  async send(request: ProxyRequest, signal: AbortSignal): Promise<ProxyResult> {
    if (!this.keys.proxy) throw new ApiError("unauthorized", "A proxy key is needed to send requests");
    const headers = new Headers(request.headers);
    headers.set("X-API-Key", this.keys.proxy);
    // With cache "no-store" the browser would add "no-cache", telling the gateway to skip its
    // cache. These two values leave the gateway's lookup behaviour unchanged.
    if (!headers.has("cache-control")) headers.set("Cache-Control", "max-age=86400");
    if (!headers.has("pragma")) headers.set("Pragma", "gateforge-dashboard");
    const hasBody = request.body !== "" && request.method !== "GET" && request.method !== "HEAD";
    if (hasBody && !headers.has("content-type")) headers.set("Content-Type", "application/json");

    const started = performance.now();
    let response: Response;
    let body: string;
    try {
      response = await fetch(proxyUrl(request), {
        method: request.method,
        headers,
        body: hasBody ? request.body : null,
        credentials: "omit",
        // A redirect from an upstream must not take the key anywhere else.
        redirect: "manual",
        referrerPolicy: "no-referrer",
        cache: "no-store",
        signal,
      });
      body = await response.text();
    } catch (error) {
      if (signal.aborted) throw error;
      throw new ApiError("network", "The gateway cannot be reached");
    }
    assertFromGateway(response);
    return {
      status: response.status,
      durationMs: performance.now() - started,
      headers: [...response.headers],
      body: body.slice(0, MAX_SHOWN),
      truncated: body.length > MAX_SHOWN,
      simulated: false,
    };
  }

  async invalidate(service: string): Promise<void> {
    await call(`/admin/cache/${encodeURIComponent(service)}`, { method: "DELETE", key: this.adminKey() });
  }
}
