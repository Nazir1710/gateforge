import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";
import type { Plugin, ProxyOptions } from "vite";
import { defineConfig } from "vitest/config";

// Where the dev and preview servers forward gateway paths. Read by Node only: it is not
// a VITE_ variable, so it never reaches the browser bundle.
const gateway = process.env.GATEFORGE_URL ?? "http://127.0.0.1:8000";
const upstreamPolicy = "sandbox; default-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
const browserControlHeaders = new Set([
  "alt-svc", "clear-site-data", "content-security-policy-report-only", "link", "location", "nel", "refresh",
  "report-to", "reporting-endpoints", "service-worker-allowed", "set-cookie", "set-cookie2",
]);

const upstreamProxy: ProxyOptions = {
  target: gateway,
  configure(proxy) {
    proxy.on("proxyRes", ({ headers }) => {
      for (const name of Object.keys(headers)) {
        if (browserControlHeaders.has(name) || name.startsWith("access-control-")) delete headers[name];
      }
      // Fetch can still read the body. A browser navigation must never render it as our app.
      headers["content-disposition"] = "attachment";
      headers["content-security-policy"] = upstreamPolicy;
      headers["x-content-type-options"] = "nosniff";
      headers["x-frame-options"] = "DENY";
      headers["cross-origin-resource-policy"] = "same-origin";
      headers["referrer-policy"] = "no-referrer";
      headers["cache-control"] = "no-store";
    });
  },
};

const gatewayProxy: Record<string, ProxyOptions> = {
  "^/proxy(/|\\?|$)": upstreamProxy,
  ...Object.fromEntries(["/health", "/admin", "/metrics", "/docs", "/openapi.json"].map((path) => [
    `^${path.replace(".", "\\.")}(/|\\?|$)`, { target: gateway },
  ])),
};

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
    generateBundle(_, bundle) {
      if (!demo) return;
      for (const asset of Object.values(bundle)) {
        if (asset.type === "chunk" && Object.entries(asset.modules).some(([id, module]) =>
          /[/\\]src[/\\]api[/\\]live\.ts$/.test(id) && module.renderedLength > 0)) {
          this.error("The offline demo build included the live gateway client");
        }
      }
    },
  };
}

export default defineConfig(({ mode }) => {
  const demo = mode === "demo";
  const proxy = demo ? {} : gatewayProxy;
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
    server: { host: "127.0.0.1", proxy, cors: false, fs: { allow: [fileURLToPath(new URL(".", import.meta.url))] } },
    preview: {
      host: "127.0.0.1", proxy, cors: false,
      // A <meta> policy cannot forbid framing; a real host should send these too.
      headers: { "Content-Security-Policy": "frame-ancestors 'none'", "X-Frame-Options": "DENY" },
    },
    test: { environment: "node", include: ["src/**/*.test.ts"] },
  };
});
