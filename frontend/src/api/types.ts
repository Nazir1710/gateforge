/**
 * Response models of the GateForge endpoints this dashboard reads. They mirror the
 * Pydantic models in gateforge/analytics.py; `npm run e2e` compares the field lists
 * below with the running gateway's OpenAPI schema.
 */

export interface PublicHealth {
  status: string;
  version: string;
}

export type ReadyReason =
  | "ready"
  | "starting"
  | "no_services"
  | "no_proxy_keys"
  | "no_routable_service"
  | "rate_limiter_unavailable";

export type Strategy = "round_robin" | "weighted_round_robin" | "least_active";
export type CircuitState = "disabled" | "closed" | "open" | "half_open";
export type StatusClass = "1xx" | "2xx" | "3xx" | "4xx" | "5xx" | "other";

export interface Traffic {
  completed: number;
  errors: number;
  status_classes: Record<StatusClass, number>;
}

export interface Quotas {
  allowed: number;
  rejected: number;
  unavailable: number;
}

export interface CacheCounters {
  hits: number;
  misses: number;
  bypasses: number;
  stores: number;
  coalesced: number;
  errors: number;
}

export interface BackendSnapshot {
  id: string;
  healthy: boolean;
  routable: boolean;
  circuit: CircuitState;
  active_requests: number;
  request_attempts: number;
  request_failures: number;
}

export interface ServiceSnapshot {
  schema_version: 1;
  scope: "worker";
  service: string;
  strategy: Strategy;
  requests: Traffic;
  rate_limit: Quotas;
  cache: CacheCounters | null;
  upstreams: BackendSnapshot[];
}

export interface Services {
  schema_version: 1;
  scope: "worker";
  services: ServiceSnapshot[];
}

export interface Overview {
  schema_version: 1;
  scope: "worker";
  live: boolean;
  ready: boolean;
  reason: ReadyReason;
  version: string;
  uptime_seconds: number;
  service_count: number;
  routable_service_count: number;
  upstream_count: number;
  healthy_upstream_count: number;
  active_requests: number;
  incoming_requests: number;
  requests: Traffic;
  rate_limit: Quotas;
  cache: CacheCounters;
}

type Fields<T> = Record<keyof T, true>;

/** Every field of each model, checked by the compiler against the interfaces above. */
export const MODEL_FIELDS = {
  Overview: {
    schema_version: true, scope: true, live: true, ready: true, reason: true, version: true,
    uptime_seconds: true, service_count: true, routable_service_count: true, upstream_count: true,
    healthy_upstream_count: true, active_requests: true, incoming_requests: true, requests: true,
    rate_limit: true, cache: true,
  } satisfies Fields<Overview>,
  Services: { schema_version: true, scope: true, services: true } satisfies Fields<Services>,
  ServiceSnapshot: {
    schema_version: true, scope: true, service: true, strategy: true, requests: true, rate_limit: true,
    cache: true, upstreams: true,
  } satisfies Fields<ServiceSnapshot>,
  BackendSnapshot: {
    id: true, healthy: true, routable: true, circuit: true, active_requests: true, request_attempts: true,
    request_failures: true,
  } satisfies Fields<BackendSnapshot>,
  Traffic: { completed: true, errors: true, status_classes: true } satisfies Fields<Traffic>,
  Quotas: { allowed: true, rejected: true, unavailable: true } satisfies Fields<Quotas>,
  Cache: {
    hits: true, misses: true, bypasses: true, stores: true, coalesced: true, errors: true,
  } satisfies Fields<CacheCounters>,
};
