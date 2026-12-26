import type { BackendSnapshot, CircuitState, ServiceSnapshot, Strategy } from "../api/types";
import { Status, type Tone } from "./ui";

export const STRATEGY_LABELS: Record<Strategy, string> = {
  round_robin: "Round robin",
  weighted_round_robin: "Weighted round robin",
  least_active: "Least active requests",
};

const CIRCUITS: Record<CircuitState, [Tone, string]> = {
  closed: ["good", "Closed"],
  half_open: ["warning", "Half-open"],
  open: ["critical", "Open"],
  disabled: ["neutral", "Disabled"],
};

export function Circuit({ state }: { state: CircuitState }) {
  const [tone, label] = CIRCUITS[state];
  return <Status tone={tone}>{label}</Status>;
}

export function Health({ healthy }: { healthy: boolean }) {
  return <Status tone={healthy ? "good" : "critical"}>{healthy ? "Healthy" : "Unhealthy"}</Status>;
}

export function ServiceState({ service }: { service: ServiceSnapshot }) {
  const usable = (backend: BackendSnapshot) => backend.routable;
  if (!service.upstreams.some(usable)) return <Status tone="critical">Unavailable</Status>;
  if (!service.upstreams.every(usable)) return <Status tone="warning">Degraded</Status>;
  return <Status tone="good">Available</Status>;
}
