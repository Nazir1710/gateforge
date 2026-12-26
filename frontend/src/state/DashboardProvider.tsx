import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ApiError } from "../api/client";
import { LiveSource, type Keys } from "../api/live";
import type { GatewaySource, ProxyRequest, Snapshot } from "../api/source";
import { DemoSource } from "../demo/source";
import { DashboardContext, type Dashboard, type Mode, type SentRequest, type TrafficPoint } from "./context";

const HISTORY = 60;
const SENT_KEPT = 20;
const NO_KEYS: Keys = { admin: "", proxy: "" };

interface Watched {
  source: GatewaySource | null;
  snapshot: Snapshot | null;
  error: ApiError | null;
  traffic: TrafficPoint[];
}

const NOTHING: Watched = { source: null, snapshot: null, error: null, traffic: [] };

/** Requests and 5xx replies on the proxy routes. The dashboard's own calls are not among them. */
export function proxied(snapshot: Snapshot) {
  return snapshot.services.reduce(
    (total, service) => ({
      completed: total.completed + service.requests.completed,
      errors: total.errors + service.requests.errors,
    }),
    { completed: 0, errors: 0 },
  );
}

function nextWatched(previous: Watched, source: GatewaySource, snapshot: Snapshot): Watched {
  const before = previous.source === source ? previous.snapshot : null;
  // A lower uptime means the gateway restarted and its counters began again.
  if (!before || snapshot.overview.uptime_seconds < before.overview.uptime_seconds) {
    return { source, snapshot, error: null, traffic: [] };
  }
  const now = proxied(snapshot);
  const then = proxied(before);
  const point = {
    time: snapshot.fetchedAt,
    completed: Math.max(0, now.completed - then.completed),
    errors: Math.max(0, now.errors - then.errors),
  };
  return { source, snapshot, error: null, traffic: [...previous.traffic, point].slice(-HISTORY) };
}

export function DashboardProvider({ children, openConnection }: { children: ReactNode; openConnection: () => void }) {
  const [mode, setModeState] = useState<Mode>(__DEMO_ONLY__ ? "demo" : "live");
  // Keys live only in this component's memory. Reloading the page forgets them.
  const [keys, setKeysState] = useState<Keys>(NO_KEYS);
  const [session, setSession] = useState(0);
  const setMode = useCallback((next: Mode) => {
    setModeState(next);
    setSession((value) => value + 1);
  }, []);
  const setKeys = useCallback((next: Keys) => {
    setKeysState(next);
    setSession((value) => value + 1);
  }, []);
  const [demo] = useState(() => new DemoSource());
  const source = useMemo<GatewaySource>(() => {
    // A plain `if` lets the public demo build drop the live client altogether.
    if (__DEMO_ONLY__) return demo;
    return mode === "demo" ? demo : new LiveSource(keys);
  }, [mode, keys, demo]);

  const [watched, setWatched] = useState<Watched>(NOTHING);
  const [refreshSeconds, setRefreshSeconds] = useState(5);
  const [tick, setTick] = useState(0);
  const [busy, setBusy] = useState(false);
  const [sent, setSent] = useState<{ source: GatewaySource | null; items: SentRequest[] }>({ source: null, items: [] });
  const sentId = useRef(0);
  const canWatch = source.mode === "demo" || keys.admin !== "";
  const refresh = useCallback(() => setTick((value) => value + 1), []);

  useEffect(() => {
    if (!canWatch) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;

    let first = true;
    const load = async () => {
      let keepGoing = true;
      // Later readings pause while the tab is hidden.
      if (first || !document.hidden) {
        first = false;
        setBusy(true);
        try {
          const snapshot = await source.snapshot(controller.signal);
          if (controller.signal.aborted) return;
          setWatched((previous) => nextWatched(previous, source, snapshot));
        } catch (error) {
          if (controller.signal.aborted) return;
          const failure = error instanceof ApiError ? error : new ApiError("contract", "Unexpected response");
          // Repeating a refused key would only add authentication failures to the gateway.
          keepGoing = failure.kind !== "unauthorized" && failure.kind !== "forbidden";
          setWatched((previous) => ({
            source,
            snapshot: previous.source === source && keepGoing ? previous.snapshot : null,
            error: failure,
            traffic: previous.source === source ? previous.traffic : [],
          }));
        }
        setBusy(false);
      }
      if (keepGoing && refreshSeconds > 0) timer = setTimeout(load, refreshSeconds * 1000);
    };

    void load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [source, canWatch, refreshSeconds, tick]);

  const send = useCallback(
    async (request: ProxyRequest, signal: AbortSignal) => {
      const result = await source.send(request, signal);
      const entry = { id: ++sentId.current, at: Date.now(), request, result };
      setSent((previous) => ({
        source,
        items: [entry, ...(previous.source === source ? previous.items : [])].slice(0, SENT_KEPT),
      }));
      return result;
    },
    [source],
  );

  // Data fetched by an earlier source (another mode or another key) is never shown.
  const current = watched.source === source ? watched : NOTHING;
  const value: Dashboard = {
    mode,
    setMode,
    source,
    keys,
    session,
    setKeys,
    snapshot: current.snapshot,
    error: current.error,
    loading: canWatch && !current.snapshot && !current.error && busy,
    refresh,
    refreshSeconds,
    setRefreshSeconds,
    traffic: current.traffic,
    sent: sent.source === source ? sent.items : [],
    send,
    openConnection,
  };
  return <DashboardContext.Provider value={value}>{children}</DashboardContext.Provider>;
}
