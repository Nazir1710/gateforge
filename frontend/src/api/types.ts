/**
 * Response models of the GateForge endpoints this dashboard reads. They mirror the
 * Pydantic models in gateforge/analytics.py. The checks below validate live responses
 * and are compared with the gateway's OpenAPI schema by `npm run e2e`.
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

type Model = "Overview" | "Services" | "ServiceSnapshot" | "BackendSnapshot" | "Traffic" | "Quotas" | "Cache";
type Field = { type: "integer" | "number" | "string" | "boolean" | "null" }
  | { const: string | number } | { enum: readonly string[] } | { model: Model }
  | { items: Field } | { anyOf: readonly Field[] } | { statusClasses: true };
type Fields<T> = Record<keyof T, Field>;

const integer = { type: "integer" } as const;
const string = { type: "string" } as const;
const boolean = { type: "boolean" } as const;
const version = { schema_version: { const: 1 }, scope: { const: "worker" } } as const;
const snapshot = { requests: { model: "Traffic" }, rate_limit: { model: "Quotas" } } as const;

export const MODEL_FIELDS = {
  Overview: {
    ...version, ...snapshot, live: boolean, ready: boolean, version: string,
    reason: { enum: ["ready", "starting", "no_services", "no_proxy_keys", "no_routable_service", "rate_limiter_unavailable"] },
    uptime_seconds: { type: "number" }, service_count: integer, routable_service_count: integer,
    upstream_count: integer, healthy_upstream_count: integer, active_requests: integer,
    incoming_requests: integer, cache: { model: "Cache" },
  } satisfies Fields<Overview>,
  Services: { ...version, services: { items: { model: "ServiceSnapshot" } } } satisfies Fields<Services>,
  ServiceSnapshot: {
    ...version, ...snapshot, service: string, strategy: { enum: ["round_robin", "weighted_round_robin", "least_active"] },
    cache: { anyOf: [{ model: "Cache" }, { type: "null" }] }, upstreams: { items: { model: "BackendSnapshot" } },
  } satisfies Fields<ServiceSnapshot>,
  BackendSnapshot: {
    id: string, healthy: boolean, routable: boolean, circuit: { enum: ["disabled", "closed", "open", "half_open"] },
    active_requests: integer, request_attempts: integer, request_failures: integer,
  } satisfies Fields<BackendSnapshot>,
  Traffic: { completed: integer, errors: integer, status_classes: { statusClasses: true } } satisfies Fields<Traffic>,
  Quotas: { allowed: integer, rejected: integer, unavailable: integer } satisfies Fields<Quotas>,
  Cache: {
    hits: integer, misses: integer, bypasses: integer, stores: integer, coalesced: integer, errors: integer,
  } satisfies Fields<CacheCounters>,
};

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isField(field: Field, value: unknown): boolean {
  if ("model" in field) return matchesModel(field.model, value);
  if ("items" in field) return Array.isArray(value) && value.every((item: unknown) => isField(field.items, item));
  if ("anyOf" in field) return field.anyOf.some((option) => isField(option, value));
  if ("enum" in field) return typeof value === "string" && field.enum.includes(value);
  if ("const" in field) return field.const === value;
  if ("statusClasses" in field) {
    return isObject(value) && ["1xx", "2xx", "3xx", "4xx", "5xx", "other"].every((key) => isField(integer, value[key]));
  }
  if (field.type === "null") return value === null;
  if (field.type === "integer") return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
  if (field.type === "number") return typeof value === "number" && Number.isFinite(value) && value >= 0;
  return typeof value === field.type;
}

function matchesModel(model: Model, value: unknown): boolean {
  return isObject(value) && Object.entries(MODEL_FIELDS[model]).every(([key, field]) => isField(field, value[key]));
}

export const isOverview = (value: unknown): value is Overview => matchesModel("Overview", value);
export const isServices = (value: unknown): value is Services => matchesModel("Services", value);
