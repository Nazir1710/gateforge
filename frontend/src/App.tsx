import {
  Activity, BookOpen, Database, FlaskConical, Gauge, KeyRound, LayoutDashboard, Menu, Moon, PanelLeftClose,
  PanelLeftOpen, RefreshCw, Server, Sun, X, type LucideIcon,
} from "lucide-react";
import { useEffect, useState, useSyncExternalStore, type ComponentType } from "react";

import { ConnectionDialog } from "./components/ConnectionDialog";
import { Button } from "./components/ui";
import { Cache } from "./pages/Cache";
import { Docs } from "./pages/Docs";
import { UpstreamHealth } from "./pages/Health";
import { Overview } from "./pages/Overview";
import { Playground } from "./pages/Playground";
import { RateLimiting } from "./pages/RateLimiting";
import { Services } from "./pages/Services";
import { useDashboard } from "./state/context";
import { DashboardProvider } from "./state/DashboardProvider";

const PAGES: { id: string; title: string; icon: LucideIcon; page: ComponentType }[] = [
  { id: "overview", title: "Overview", icon: LayoutDashboard, page: Overview },
  { id: "services", title: "Services", icon: Server, page: Services },
  { id: "health", title: "Upstream health", icon: Activity, page: UpstreamHealth },
  { id: "playground", title: "API playground", icon: FlaskConical, page: Playground },
  { id: "rate-limiting", title: "Rate limiting", icon: Gauge, page: RateLimiting },
  { id: "cache", title: "Cache", icon: Database, page: Cache },
  { id: "docs", title: "Monitoring and docs", icon: BookOpen, page: Docs },
];

// Hash routes need no server rewrites, so any static host can serve the build.
const subscribe = (notify: () => void) => {
  window.addEventListener("hashchange", notify);
  return () => window.removeEventListener("hashchange", notify);
};
const currentHash = () => window.location.hash.replace(/^#\/?/, "");

function useTheme() {
  const [light, setLight] = useState(() => localStorage.getItem("theme") === "light");
  useEffect(() => {
    document.documentElement.classList.toggle("light", light);
    localStorage.setItem("theme", light ? "light" : "dark");
  }, [light]);
  return [light, () => setLight((value) => !value)] as const;
}

function Navigation({ active, collapsed, onNavigate }: { active: string; collapsed: boolean; onNavigate?: () => void }) {
  return (
    <nav aria-label="Pages">
      <ul className="space-y-0.5">
        {PAGES.map(({ id, title, icon: Icon }) => (
          <li key={id}>
            <a href={`#/${id}`} onClick={onNavigate} aria-current={id === active ? "page" : undefined}
              title={collapsed ? title : undefined}
              className={`flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm text-ink no-underline ${
                id === active ? "bg-raised font-medium" : "hover:bg-raised"} ${collapsed ? "justify-center" : ""}`}>
              <Icon aria-hidden className="size-4 shrink-0" />
              <span className={collapsed ? "sr-only" : ""}>{title}</span>
            </a>
          </li>
        ))}
      </ul>
    </nav>
  );
}

function ModeSwitch() {
  const { mode, setMode } = useDashboard();
  if (__DEMO_ONLY__) return <span className="text-sm text-muted">Sample data only</span>;
  return (
    <fieldset className="flex rounded-md border border-line p-0.5 text-sm">
      <legend className="sr-only">Data source</legend>
      {([["live", "Live"], ["demo", "Sample data"]] as const).map(([value, label]) => (
        <label key={value} className={`cursor-pointer rounded px-2.5 py-1 has-focus-visible:outline-2 has-focus-visible:outline-accent ${
          mode === value ? "bg-raised font-medium" : "text-muted"}`}>
          <input type="radio" name="mode" value={value} checked={mode === value} onChange={() => setMode(value)}
            className="sr-only" />
          {label}
        </label>
      ))}
    </fieldset>
  );
}

function Shell({ connecting, closeConnection }: { connecting: boolean; closeConnection: () => void }) {
  const { mode, keys, session, snapshot, refresh, refreshSeconds, setRefreshSeconds, openConnection } = useDashboard();
  const hash = useSyncExternalStore(subscribe, currentHash);
  const active = PAGES.find((item) => item.id === hash) ?? PAGES[0]!;
  const [collapsed, setCollapsed] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [light, toggleTheme] = useTheme();
  const Page = active.page;

  useEffect(() => {
    document.title = `${active.title} · GateForge`;
  }, [active.title]);

  const connected = keys.admin || keys.proxy;
  return (
    <div className="flex min-h-screen">
      <a href="#content" onClick={(event) => { event.preventDefault(); document.getElementById("content")?.focus(); }}
        className="sr-only focus:not-sr-only focus:absolute focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-surface focus:px-3 focus:py-2">
        Skip to content
      </a>
      <aside className={`hidden shrink-0 border-r border-line bg-surface md:block ${collapsed ? "w-14" : "w-56"}`}>
        <div className="sticky top-0 flex h-screen flex-col p-2">
        <p className={`mb-3 px-2.5 py-1.5 font-semibold ${collapsed ? "text-center" : ""}`}>{collapsed ? "GF" : "GateForge"}</p>
        <Navigation active={active.id} collapsed={collapsed} />
        <Button className="mt-auto" onClick={() => setCollapsed(!collapsed)}
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"} aria-expanded={!collapsed}>
          {collapsed ? <PanelLeftOpen aria-hidden className="size-4" /> : <><PanelLeftClose aria-hidden className="size-4" />Collapse</>}
        </Button>
        </div>
      </aside>

      {menuOpen && (
        <div className="fixed inset-0 z-40 md:hidden">
          <button type="button" aria-label="Close menu" className="absolute inset-0 bg-black/55" onClick={() => setMenuOpen(false)} />
          <div className="relative h-full w-64 overflow-y-auto border-r border-line bg-surface p-3">
            <div className="mb-3 flex items-center justify-between">
              <p className="px-2.5 font-semibold">GateForge</p>
              <Button aria-label="Close menu" onClick={() => setMenuOpen(false)}><X aria-hidden className="size-4" /></Button>
            </div>
            <Navigation active={active.id} collapsed={false} onNavigate={() => setMenuOpen(false)} />
          </div>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex flex-wrap items-center gap-2 border-b border-line bg-surface px-4 py-2.5">
          <Button className="md:hidden" aria-label="Open menu" aria-expanded={menuOpen} onClick={() => setMenuOpen(true)}>
            <Menu aria-hidden className="size-4" />
          </Button>
          <h1 className="mr-auto text-base font-semibold">{active.title}</h1>
          <ModeSwitch />
          {(mode === "demo" || keys.admin) && (
            <>
              <label className="flex items-center gap-1.5 text-sm text-muted">
                <span className="sr-only sm:not-sr-only">Refresh</span>
                <select className="!w-auto" value={refreshSeconds} onChange={(event) => setRefreshSeconds(Number(event.target.value))}>
                  <option value={0}>Off</option>
                  <option value={5}>5 s</option>
                  <option value={15}>15 s</option>
                  <option value={60}>60 s</option>
                </select>
              </label>
              <Button aria-label="Refresh now" onClick={refresh}><RefreshCw aria-hidden className="size-4" /></Button>
            </>
          )}
          {mode === "live" && (
            <Button onClick={openConnection}>
              <KeyRound aria-hidden className="size-4" />
              {connected ? "Keys set" : "Keys"}
            </Button>
          )}
          <Button aria-label={light ? "Use dark theme" : "Use light theme"} onClick={toggleTheme}>
            {light ? <Moon aria-hidden className="size-4" /> : <Sun aria-hidden className="size-4" />}
          </Button>
        </header>

        {mode === "demo" && (
          <p className="border-b border-warning bg-surface px-4 py-2 text-sm">
            <strong>Sample data.</strong> Every figure and response here is invented or simulated in your browser. No
            gateway is being read and these are not measurements.
          </p>
        )}
        <main id="content" tabIndex={-1} className="mx-auto w-full max-w-[90rem] flex-1 p-4 outline-none">
          {/* A new source starts each page afresh, so no result survives a change of mode or key. */}
          <Page key={`${active.id}-${session}`} />
        </main>
        <footer className="px-4 py-3 text-xs text-muted">
          {mode === "demo" ? "Sample data"
            : snapshot ? `Statistics are those of the worker that answered, read at ${new Date(snapshot.fetchedAt).toLocaleTimeString([], { hour12: false })}`
              : "Live mode"}
        </footer>
      </div>
      {connecting && !__DEMO_ONLY__ && <ConnectionDialog onClose={closeConnection} />}
    </div>
  );
}

export function App() {
  const [connecting, setConnecting] = useState(false);
  return (
    <DashboardProvider openConnection={() => setConnecting(true)}>
      <Shell connecting={connecting} closeConnection={() => setConnecting(false)} />
    </DashboardProvider>
  );
}
