import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

// Where the dev and preview servers forward gateway paths. Read by Node only: it is not
// a VITE_ variable, so it never reaches the browser bundle.
const gateway = process.env.GATEFORGE_URL ?? "http://127.0.0.1:8000";
// The browser then sees the dashboard and gateway as one origin, so no CORS is needed.
const proxy = Object.fromEntries(
  ["/health", "/proxy", "/admin", "/metrics", "/docs", "/openapi.json"].map((path) => [
    `^${path.replace(".", "\\.")}(/|\\?|$)`,
    { target: gateway },
  ]),
);

/** A Content-Security-Policy for built pages. The dev server needs inline scripts, so it has none. */
function contentSecurityPolicy(demo: boolean): Plugin {
  const policy = [
    "default-src 'none'",
    "script-src 'self'",
    // Chart and layout libraries set style attributes.
    "style-src 'self' 'unsafe-inline'",
    "img-src 'self' data:",
    // The public demo cannot make any network request at all.
    `connect-src ${demo ? "'none'" : "'self'"}`,
    "base-uri 'none'",
    "form-action 'none'",
  ].join("; ");
  return {
    name: "gateforge-csp",
    apply: "build",
    transformIndexHtml: () => [
      { tag: "meta", attrs: { "http-equiv": "Content-Security-Policy", content: policy }, injectTo: "head-prepend" },
    ],
  };
}

export default defineConfig(({ mode }) => {
  const demo = mode === "demo";
  return {
    // Relative asset paths let a static host serve the build from any sub-path.
    base: "./",
    plugins: [react(), tailwindcss(), contentSecurityPolicy(demo)],
    define: { __DEMO_ONLY__: JSON.stringify(demo) },
    build: {
      modulePreload: { polyfill: false },
      // The chart library changes rarely, so it gets its own cacheable file.
      rolldownOptions: {
        output: { codeSplitting: { groups: [{ name: "charts", test: /node_modules[\\/](recharts|d3-|victory-vendor)/ }] } },
      },
    },
    // Same-origin only. Vite would otherwise let pages on other local ports read proxied replies.
    server: { host: "127.0.0.1", proxy, cors: false },
    preview: {
      host: "127.0.0.1", proxy, cors: false,
      // A <meta> policy cannot forbid framing; a real host should send these too.
      headers: { "Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY" },
    },
    test: { environment: "node", include: ["src/**/*.test.ts"] },
  };
});
