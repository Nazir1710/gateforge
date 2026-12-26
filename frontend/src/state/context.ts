import { createContext, useContext } from "react";

import type { ApiError } from "../api/client";
import type { Keys } from "../api/live";
import type { GatewaySource, ProxyRequest, ProxyResult, Snapshot } from "../api/source";

export type Mode = "live" | "demo";

export interface TrafficPoint {
  time: number;
  completed: number;
  errors: number;
}

export interface SentRequest {
  id: number;
  at: number;
  request: Pick<ProxyRequest, "service" | "method" | "path" | "query">;
  result: ProxyResult;
}

export interface Dashboard {
  mode: Mode;
  setMode: (mode: Mode) => void;
  source: GatewaySource;
  keys: Keys;
  /** Changes whenever the mode or keys do, so pages can discard earlier results. */
  session: number;
  setKeys: (keys: Keys) => void;
  snapshot: Snapshot | null;
  error: ApiError | null;
  loading: boolean;
  refresh: () => void;
  refreshSeconds: number;
  setRefreshSeconds: (seconds: number) => void;
  /** Requests completed between refreshes since this page started watching. */
  traffic: TrafficPoint[];
  sent: SentRequest[];
  send: (request: ProxyRequest, signal: AbortSignal) => Promise<ProxyResult>;
  openConnection: () => void;
}

export const DashboardContext = createContext<Dashboard | null>(null);

export function useDashboard(): Dashboard {
  const value = useContext(DashboardContext);
  if (!value) throw new Error("useDashboard needs a DashboardProvider");
  return value;
}
