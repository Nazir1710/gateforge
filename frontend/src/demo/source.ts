/**
 * The public demo: invented data and a small in-browser imitation of the gateway's quota
 * and cache behaviour. Nothing here talks to a server, and no number is a measurement.
 */
import { ApiError } from "../api/client";
import type { Histogram, MetricsSummary } from "../api/prometheus";
import type { GatewaySource, ProxyRequest, ProxyResult, Snapshot } from "../api/source";
import type { BackendSnapshot, CacheCounters, ServiceSnapshot, Strategy, Traffic } from "../api/types";

export const DEMO_QUOTA = { capacity: 10, refillPerSecond: 1 };
export const DEMO_CACHE_TTL = 30;
export const DEMO_SERVICES = ["catalog", "orders", "payments"] as const;
export const DEMO_METHODS = ["GET", "POST"] as const;

const BOUNDS = [0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30, Infinity];

const backend = (index: number, attempts: number, overrides: Partial<BackendSnapshot> = {}): BackendSnapshot => ({
  id: `backend-${index}`,
  healthy: true,
  routable: true,
  circuit: "closed",
  active_requests: 0,
  request_attempts: attempts,
  request_failures: 0,
  ...overrides,
});

const traffic = (ok: number, client: number, server: number): Traffic => ({
  completed: ok + client + server,
  errors: server,
  status_classes: { "1xx": 0, "2xx": ok, "3xx": 0, "4xx": client, "5xx": server, other: 0 },
});

const histogram = (counts: number[]): Histogram => {
  const count = counts.reduce((total, value) => total + value, 0);
  const sum = counts.reduce((total, value, index) => {
    const upper = BOUNDS[index] ?? 30;
    return total + value * (Number.isFinite(upper) ? upper * 0.7 : 30);
  }, 0);
  return { bounds: BOUNDS, counts, count, sum };
};

interface Service {
  strategy: Strategy;
  requests: Traffic;
  allowed: number;
  rejected: number;
  cache: CacheCounters | null;
  upstreams: BackendSnapshot[];
  latency: number[];
}

function sampleServices(): Record<string, Service> {
  return {
    catalog: {
      strategy: "round_robin",
      requests: traffic(1180, 34, 2),
      allowed: 1182,
      rejected: 34,
      cache: { hits: 642, misses: 298, bypasses: 57, stores: 281, coalesced: 19, errors: 0 },
      upstreams: [backend(1, 171), backend(2, 170)],
      latency: [610, 190, 140, 120, 90, 40, 18, 6, 2, 0, 0, 0, 0, 0],
    },
    orders: {
      strategy: "weighted_round_robin",
      requests: traffic(742, 21, 17),
      allowed: 759,
      rejected: 21,
      cache: null,
      upstreams: [
        backend(1, 402),
        backend(2, 271),
        backend(3, 86, { healthy: false, routable: false, request_failures: 14 }),
      ],
      latency: [20, 80, 240, 260, 110, 42, 18, 7, 3, 0, 0, 0, 0, 0],
    },
    payments: {
      strategy: "least_active",
      requests: traffic(388, 9, 11),
      allowed: 399,
      rejected: 9,
      cache: null,
      upstreams: [
        backend(1, 357),
        backend(2, 42, { routable: false, circuit: "open", request_failures: 8 }),
      ],
      latency: [0, 6, 40, 130, 150, 56, 18, 6, 2, 0, 0, 0, 0, 0],
    },
  };
}

export class DemoSource implements GatewaySource {
  readonly mode = "demo";
  private readonly now: () => number;
  private readonly delayMs: number;
  // A Map, so a name such as "constructor" is simply absent.
  private readonly services = new Map(Object.entries(sampleServices()));
  private readonly started: number;
  private readonly cached = new Map<string, { sequence: number; expires: number; stored: number }>();
  private tokens = DEMO_QUOTA.capacity;
  private refilled: number;
  private sequence = 0;

  constructor(now: () => number = Date.now, delayMs = 120) {
    this.now = now;
    this.delayMs = delayMs;
    this.started = now();
    this.refilled = now();
  }

  private pause(): Promise<void> {
    return new Promise((resolve) => setTimeout(resolve, this.delayMs));
  }

  async snapshot(): Promise<Snapshot> {
    await this.pause();
    const services: ServiceSnapshot[] = [...this.services].map(([name, item]) => ({
      schema_version: 1,
      scope: "worker",
      service: name,
      strategy: item.strategy,
      requests: structuredClone(item.requests),
      rate_limit: { allowed: item.allowed, rejected: item.rejected, unavailable: 0 },
      cache: item.cache && { ...item.cache },
      upstreams: item.upstreams.map((upstream) => ({ ...upstream })),
    }));
    const total = <K extends string>(pick: (service: ServiceSnapshot) => Record<K, number>, key: K) =>
      services.reduce((sum, service) => sum + pick(service)[key], 0);
    const backends = services.flatMap((service) => service.upstreams);
    const requests: Traffic = {
      completed: services.reduce((sum, service) => sum + service.requests.completed, 0),
      errors: services.reduce((sum, service) => sum + service.requests.errors, 0),
      status_classes: {
        "1xx": 0,
        "2xx": total((s) => s.requests.status_classes, "2xx"),
        "3xx": 0,
        "4xx": total((s) => s.requests.status_classes, "4xx"),
        "5xx": total((s) => s.requests.status_classes, "5xx"),
        other: 0,
      },
    };
    const cacheTotal = (key: keyof CacheCounters) =>
      services.reduce((sum, service) => sum + (service.cache?.[key] ?? 0), 0);

    const metrics: MetricsSummary = {
      latency: new Map([...this.services].map(([name, item]) => [name, histogram(item.latency)])),
      healthChecks: new Map([
        ["orders/backend-1", { success: 720, failure: 0 }],
        ["orders/backend-2", { success: 718, failure: 2 }],
        ["orders/backend-3", { success: 650, failure: 70 }],
      ]),
      transitions: [{ service: "payments", upstream: "backend-2", from: "closed", to: "open", count: 1 }],
      failovers: new Map([["orders", { attempted: 9, succeeded: 8, failed: 1 }]]),
    };

    return {
      overview: {
        schema_version: 1,
        scope: "worker",
        live: true,
        ready: true,
        reason: "ready",
        version: "sample",
        uptime_seconds: 3600 + (this.now() - this.started) / 1000,
        service_count: services.length,
        routable_service_count: services.filter((s) => s.upstreams.some((u) => u.routable)).length,
        upstream_count: backends.length,
        healthy_upstream_count: backends.filter((u) => u.healthy).length,
        active_requests: 1,
        incoming_requests: requests.completed,
        requests,
        rate_limit: {
          allowed: total((s) => s.rate_limit, "allowed"),
          rejected: total((s) => s.rate_limit, "rejected"),
          unavailable: 0,
        },
        cache: {
          hits: cacheTotal("hits"), misses: cacheTotal("misses"), bypasses: cacheTotal("bypasses"),
          stores: cacheTotal("stores"), coalesced: cacheTotal("coalesced"), errors: cacheTotal("errors"),
        },
      },
      services,
      metrics,
      fetchedAt: this.now(),
    };
  }

  private takeToken(): boolean {
    const now = this.now();
    this.tokens = Math.min(
      DEMO_QUOTA.capacity,
      this.tokens + ((now - this.refilled) / 1000) * DEMO_QUOTA.refillPerSecond,
    );
    this.refilled = now;
    if (this.tokens < 1) return false;
    this.tokens -= 1;
    return true;
  }

  async send(request: ProxyRequest): Promise<ProxyResult> {
    const service = this.services.get(request.service);
    if (!service) {
      throw new ApiError("http", `The sample has only: ${DEMO_SERVICES.join(", ")}`, 404);
    }
    if (!DEMO_METHODS.some((method) => method === request.method)) {
      throw new ApiError("http", `The demo simulates ${DEMO_METHODS.join(" and ")} only`, 405);
    }
    await this.pause();

    const allowed = this.takeToken();
    const missing = 1 - this.tokens;
    const headers: [string, string][] = [
      ["content-type", "application/json"],
      ["x-ratelimit-limit", String(DEMO_QUOTA.capacity)],
      ["x-ratelimit-remaining", String(Math.floor(this.tokens))],
      ["x-ratelimit-reset", String(Math.ceil((DEMO_QUOTA.capacity - this.tokens) / DEMO_QUOTA.refillPerSecond))],
    ];
    const finish = (status: number, body: unknown, latencyBucket: number): ProxyResult => {
      const statusClass = status < 300 ? "2xx" : status < 500 ? "4xx" : "5xx";
      service.requests.completed += 1;
      service.requests.status_classes[statusClass] += 1;
      if (status >= 500) service.requests.errors += 1;
      service.latency[latencyBucket] = (service.latency[latencyBucket] ?? 0) + 1;
      return {
        status,
        durationMs: this.delayMs,
        headers,
        body: JSON.stringify(body, null, 2),
        truncated: false,
        simulated: true,
      };
    };

    if (!allowed) {
      service.rejected += 1;
      headers.push(["retry-after", String(Math.max(1, Math.ceil(missing / DEMO_QUOTA.refillPerSecond)))]);
      return finish(429, { detail: "Rate limit exceeded" }, 0);
    }
    service.allowed += 1;

    const reply = (sequence: number) => ({
      simulated: true,
      service: request.service,
      method: request.method,
      path: request.path,
      query: request.query,
      sequence,
    });

    if (!service.cache) return finish(200, reply(++this.sequence), 2);

    if (request.method !== "GET" || request.headers.some(([name]) => /^(authorization|cookie)$/i.test(name))) {
      service.cache.bypasses += 1;
      headers.push(["x-gateforge-cache", "BYPASS"]);
      if (request.method !== "GET") this.cached.clear();
      return finish(200, reply(++this.sequence), 2);
    }

    const key = `${request.path}?${request.query}`;
    const entry = this.cached.get(key);
    if (entry && entry.expires > this.now()) {
      service.cache.hits += 1;
      headers.push(["age", String(Math.floor((this.now() - entry.stored) / 1000))], ["x-gateforge-cache", "HIT"]);
      return finish(200, reply(entry.sequence), 0);
    }
    service.cache.misses += 1;
    service.cache.stores += 1;
    const sequence = ++this.sequence;
    this.cached.set(key, { sequence, stored: this.now(), expires: this.now() + DEMO_CACHE_TTL * 1000 });
    headers.push(["x-gateforge-cache", "MISS"]);
    return finish(200, reply(sequence), 3);
  }

  async invalidate(service: string): Promise<void> {
    await this.pause();
    if (!this.services.get(service)?.cache) throw new ApiError("http", "Service has no cache", 404);
    this.cached.clear();
  }
}
