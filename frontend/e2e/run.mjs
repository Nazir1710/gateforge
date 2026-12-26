/**
 * Drive the built dashboard in Chrome against a real gateway and two sample upstreams,
 * all started here on free loopback ports and stopped afterwards.
 *
 * Needs: `npm run build && npm run build:demo`, Google Chrome, and a Python with
 * GateForge installed (../.venv by default, or GATEFORGE_PYTHON).
 */
import assert from "node:assert/strict";
import { execFileSync, spawn } from "node:child_process";
import { cp, mkdir, mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { existsSync } from "node:fs";
import { createServer } from "node:http";
import { createServer as createSocket } from "node:net";
import { tmpdir } from "node:os";
import { dirname, extname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";

import { chromium } from "playwright-core";

import { MODEL_FIELDS } from "../src/api/types.ts";

const frontend = dirname(dirname(fileURLToPath(import.meta.url)));
const root = dirname(frontend);
const output = join(frontend, "e2e", "output");
const venv = join(root, ".venv", "bin", "python");
const python = process.env.GATEFORGE_PYTHON ?? (existsSync(venv) ? venv : "python3");
const children = [];
const servers = [];
const problems = [];

const freePort = () => new Promise((resolve) => {
  const socket = createSocket().listen(0, "127.0.0.1", () => {
    const { port } = socket.address();
    socket.close(() => resolve(port));
  });
});

function start(command, args, env, cwd = root) {
  const child = spawn(command, args, { cwd, env: { ...process.env, ...env }, stdio: ["ignore", "ignore", "pipe"] });
  child.log = "";
  child.stderr.on("data", (chunk) => (child.log = (child.log + chunk).slice(-4000)));
  children.push(child);
  return child;
}

const stop = (child) => new Promise((resolve) => {
  if (child.exitCode !== null || child.signalCode !== null) return resolve();
  child.once("exit", resolve);
  child.kill("SIGTERM");
  setTimeout(() => child.kill("SIGKILL"), 5000).unref();
});

async function until(check, what, timeout = 20_000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    try {
      if (await check()) return;
    } catch {
      // Not there yet.
    }
    await new Promise((resolve) => setTimeout(resolve, 150));
  }
  throw new Error(`Timed out waiting for ${what}`);
}

const reachable = (url) => until(async () => (await fetch(url)).ok, url);

function makeKey(client, ...args) {
  const made = execFileSync(python, ["-m", "gateforge.keygen", "--client", client, ...args], { cwd: root });
  return JSON.parse(made.toString());
}

/** A plain static host, serving the demo build from a sub-path as GitHub Pages would. */
async function staticHost(directory) {
  const types = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css" };
  const server = createServer(async (request, response) => {
    const path = new URL(request.url, "http://host").pathname;
    try {
      const file = join(directory, path.endsWith("/") ? `${path}index.html` : path);
      const body = await readFile(file);
      response.writeHead(200, { "Content-Type": types[extname(file)] ?? "application/octet-stream" });
      response.end(body);
    } catch {
      response.writeHead(404).end();
    }
  });
  servers.push(server);
  const port = await freePort();
  await new Promise((resolve) => server.listen(port, "127.0.0.1", resolve));
  return `http://127.0.0.1:${port}`;
}

const step = (name) => console.log(`- ${name}`);

function assertWireType(expected, schema, label) {
  if ("model" in expected) assert.equal(schema.$ref, `#/components/schemas/${expected.model}`, label);
  else if ("const" in expected) assert.equal(schema.const, expected.const, label);
  else if ("enum" in expected) assert.deepEqual([...schema.enum].sort(), [...expected.enum].sort(), label);
  else if ("items" in expected) {
    assert.equal(schema.type, "array", label);
    assertWireType(expected.items, schema.items, label);
  } else if ("anyOf" in expected) {
    assert.equal(schema.anyOf?.length, expected.anyOf.length, label);
    expected.anyOf.forEach((value, index) => assertWireType(value, schema.anyOf[index], label));
  } else if ("statusClasses" in expected) {
    assert.equal(schema.type, "object", label);
    assert.equal(schema.additionalProperties.type, "integer", label);
  } else assert.equal(schema.type, expected.type, label);
}

async function documentFixture() {
  const server = createServer((request, response) => {
    const isSvg = request.url === "/image";
    response.writeHead(200, {
      "Content-Type": isSvg ? "image/svg+xml" : "text/html",
      "Content-Security-Policy": "default-src *",
      "Set-Cookie": "fixture=1",
      "Access-Control-Allow-Origin": "*",
    });
    response.end(isSvg ? '<svg xmlns="http://www.w3.org/2000/svg"/>' : "<!doctype html><p>Document fixture</p>");
  });
  servers.push(server);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return `http://127.0.0.1:${server.address().port}`;
}

async function checkUpstreamDocuments(browser, url, key) {
  const base = `${url}/proxy/auditdoc`;
  for (const [path, contentType] of [["document", "text/html"], ["image", "image/svg+xml"]]) {
    const response = await fetch(`${base}/${path}`, { headers: { "X-API-Key": key } });
    assert.equal(response.status, 200);
    assert.ok(response.headers.get("content-type").startsWith(contentType));
    assert.equal(response.headers.get("content-disposition"), "attachment");
    assert.match(response.headers.get("content-security-policy"), /^sandbox; default-src 'none';/);
    assert.equal(response.headers.get("x-content-type-options"), "nosniff");
    assert.equal(response.headers.get("set-cookie"), null);
    assert.equal(response.headers.get("access-control-allow-origin"), null);
    assert.ok((await response.text()).length > 0, "fetch can still read the original document");
  }
  const context = await browser.newContext({ extraHTTPHeaders: { "X-API-Key": key } });
  try {
    const page = await context.newPage();
    const download = page.waitForEvent("download");
    await page.goto(`${base}/document`).catch(() => undefined);
    assert.equal(await (await download).failure(), null);
  } finally {
    await context.close();
  }
}

async function main() {
  await mkdir(output, { recursive: true });
  const [portA, portB, gatewayPort, previewPort, devPort] = await Promise.all(Array.from({ length: 5 }, freePort));
  const upstream = (port, instance) => start(python,
    ["-m", "uvicorn", "examples.upstream:app", "--host", "127.0.0.1", "--port", String(port), "--no-access-log"],
    { GATEFORGE_DEMO_INSTANCE: instance });
  upstream(portA, "a");
  const second = upstream(portB, "b");

  const instances = [`http://127.0.0.1:${portA}`, `http://127.0.0.1:${portB}`];
  const admin = makeKey("ops", "--admin");
  const caller = makeKey("playground", "--service", "demo", "--service", "catalog", "--service", "resilient");
  const burster = makeKey("burst", "--service", "demo");
  const documentKey = makeKey("release-audit", "--service", "auditdoc");
  const fixture = await documentFixture();
  const gateway = start(python,
    ["-m", "uvicorn", "gateforge.main:app", "--host", "127.0.0.1", "--port", String(gatewayPort),
      "--no-proxy-headers", "--no-access-log"],
    {
      GATEFORGE_UPSTREAMS: JSON.stringify({
        demo: { instances, health_check: { interval: 0.5, timeout: 0.5, failure_threshold: 1, recovery_threshold: 2 } },
        catalog: { instances, cache: { ttl: 60, scope: "shared" } },
        resilient: { instances, health_check: null, circuit_breaker: { failure_threshold: 2, recovery_timeout: 120 } },
        auditdoc: fixture,
      }),
      GATEFORGE_API_KEYS: JSON.stringify([admin.record, caller.record, burster.record, documentKey.record]),
      GATEFORGE_RATE_LIMIT_BACKEND: "memory",
      GATEFORGE_CACHE_BACKEND: "memory",
      GATEFORGE_RATE_LIMIT_CAPACITY: "30",
      GATEFORGE_RATE_LIMIT_REFILL_RATE: "1",
      GATEFORGE_LOG_LEVEL: "OFF",
    });
  const gatewayUrl = `http://127.0.0.1:${gatewayPort}`;
  await Promise.all([...instances, gatewayUrl].map((url) => reachable(`${url}/health`)));

  step("TypeScript models match the gateway's OpenAPI schema");
  const schemas = (await (await fetch(`${gatewayUrl}/openapi.json`)).json()).components.schemas;
  for (const [name, fields] of Object.entries(MODEL_FIELDS)) {
    assert.deepEqual(Object.keys(fields).sort(), Object.keys(schemas[name].properties).sort(), name);
    assert.deepEqual(Object.keys(fields).filter((field) => !["schema_version", "scope"].includes(field)).sort(),
      [...schemas[name].required].sort(), `${name} required fields`);
    for (const [field, expected] of Object.entries(fields)) {
      assertWireType(expected, schemas[name].properties[field], `${name}.${field}`);
    }
  }

  start(process.execPath,
    [join(frontend, "node_modules", "vite", "bin", "vite.js"), "preview", "--port", String(previewPort), "--strictPort"],
    { GATEFORGE_URL: gatewayUrl }, frontend);
  const app = `http://127.0.0.1:${previewPort}`;
  await reachable(`${app}/health`);

  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    step("Upstream HTML and SVG responses are contained in dev and preview");
    start(process.execPath,
      [join(frontend, "node_modules", "vite", "bin", "vite.js"), "--port", String(devPort), "--strictPort"],
      { GATEFORGE_URL: gatewayUrl }, frontend);
    const dev = `http://127.0.0.1:${devPort}`;
    await reachable(`${dev}/health`);
    await checkUpstreamDocuments(browser, dev, documentKey.api_key);
    await checkUpstreamDocuments(browser, app, documentKey.api_key);
    const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
    const page = await context.newPage();
    const calls = [];
    page.on("request", (request) => calls.push(`${request.method()} ${new URL(request.url()).pathname}`));
    page.on("pageerror", (error) => problems.push(`page error: ${error.message}`));
    page.on("console", (message) => {
      // Chrome logs every non-2xx reply; those are provoked deliberately below.
      if (message.type() === "error" && !message.text().startsWith("Failed to load resource")) problems.push(message.text());
    });

    const see = (text) => page.getByText(text).first().waitFor({ timeout: 15_000 });
    const button = (name) => page.getByRole("button", { name, exact: true });
    const go = (title) => page.getByRole("navigation", { name: "Pages" }).getByRole("link", { name: title }).click();
    const connect = async (adminKey, proxyKey) => {
      await page.getByRole("banner").getByRole("button", { name: /^Keys/ }).click();
      await page.getByLabel("Administrator key").fill(adminKey);
      await page.getByLabel("Proxy key").fill(proxyKey);
      await button("Use keys").click();
    };
    const adminCalls = () => calls.filter((call) => call.includes(" /admin/")).length;
    const shot = async (name, options = {}) => {
      await page.mouse.move(0, 0); // No hover tooltips in the pictures.
      await page.screenshot({ path: join(output, `${name}.png`), ...options });
    };
    const noOverflow = async (where) => {
      const extra = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
      assert.ok(extra <= 0, `${where} scrolls sideways by ${extra}px`);
    };

    step("Without keys only public liveness is read");
    await page.goto(app);
    await see("Gateway is responding, version");
    await see("Administrator key needed");
    assert.equal(adminCalls(), 0);
    assert.equal(await page.evaluate(() => document.documentElement.classList.contains("light")), false, "dark by default");

    step("A wrong key is refused once and not retried");
    await connect(`gf_${"0".repeat(16)}_${"A".repeat(43)}`, "");
    await see("The key was rejected");
    await page.waitForTimeout(6500);
    assert.equal(adminCalls(), 1);

    step("A proxy key is not an administrator key");
    await connect(caller.api_key, "");
    await see("This key is not an administrator");

    step("Loading state while the first reading is slow");
    let release;
    const held = new Promise((resolve) => (release = resolve));
    await page.route("**/admin/analytics/overview", async (route) => {
      await held;
      await route.continue();
    });
    await connect(admin.api_key, caller.api_key);
    await see("Reading the gateway");
    release();
    await see("Service health");
    await page.unroute("**/admin/analytics/overview");
    await see("Ready");

    step("Playground shows a cache miss, then a hit, then a miss after a write");
    await go("API playground");
    await button("Cached read").click();
    await button("Send request").click();
    await see("Not in the cache");
    await button("Send request").click();
    await see("Answered from the cache");
    await button("Write (clears cache)").click();
    await button("Send request").click();
    await see("The cache took no part");
    await button("Cached read").click();
    await button("Send request").click();
    await see("Not in the cache");

    step("Playground input cannot name another destination");
    await page.getByRole("textbox", { name: /^Path/ }).fill("../admin/cache");
    await see("Dot segments are not allowed");
    assert.ok(await button("Send request").isDisabled());
    await page.getByRole("textbox", { name: /^Path/ }).fill("echo");
    await page.getByRole("textbox", { name: /^Headers/ }).fill("X-API-Key: nope");
    await see("Enter the key in the connection settings");
    await page.getByRole("textbox", { name: /^Headers/ }).fill("");

    step("Real echo, forbidden service and failing instance");
    await button("Echo").click();
    await button("Send request").click();
    await see('"message"');
    await button("Failing instance").click();
    for (let index = 0; index < 4; index++) {
      await button("Send request").click();
      await button("Send request").waitFor();
      await page.waitForTimeout(150);
    }
    await button("Cached read").click();
    await button("Send request").click();
    await see("Answered from the cache");
    await noOverflow("Playground");
    await shot("playground", { fullPage: true });

    step("A burst reaches 429 with the real limiter");
    await connect(admin.api_key, burster.api_key);
    await go("Rate limiting");
    await page.getByRole("spinbutton", { name: "Requests" }).fill("40");
    await button("Send burst").click();
    await see("The first rejection was request");
    await see("3 rejected with 429");
    await see("Decisions by service");
    await noOverflow("Rate limiting");
    await shot("rate-limiting", { fullPage: true });

    step("A key without access to a service sees 403");
    await page.getByRole("textbox", { name: "Service" }).fill("catalog");
    await page.waitForTimeout(3500);
    await button("Send burst").click();
    await see("1 sent, 0 rejected");
    await page.getByRole("list", { name: "Status of each request" }).getByText("403").waitFor();

    step("The forwarding server grants no cross-origin access");
    const foreign = await fetch(`${app}/health`, { headers: { Origin: "http://localhost:9999" } });
    assert.equal(foreign.headers.get("access-control-allow-origin"), null);

    step("Cache invalidation asks first, then clears");
    await go("Cache");
    await see("Cached services");
    const deletes = () => calls.filter((call) => call.startsWith("DELETE ")).length;
    await button("Invalidate").click();
    await see("Clear the cache of catalog?");
    await button("Cancel").click();
    assert.equal(deletes(), 0);
    await shot("cache", { fullPage: true });
    await button("Invalidate").click();
    await button("Clear cache").click();
    await see("Cleared the cache of catalog.");
    assert.equal(deletes(), 1);
    await connect(admin.api_key, caller.api_key);
    await go("API playground");
    await button("Cached read").click();
    await button("Send request").click();
    await see("Not in the cache");

    step("Health page follows a stopped instance and an open circuit");
    await stop(second);
    await go("Upstream health");
    await until(async () => (await page.getByRole("region", { name: "Upstream instances" }).getByText("Unhealthy").count()) > 0,
      "an unhealthy instance");
    await see("closed to open");
    await noOverflow("Upstream health");
    await shot("upstream-health", { fullPage: true });
    await go("Services");
    await see("Degraded");
    await shot("services", { fullPage: true });
    assert.ok(!(await page.content()).includes(String(portA)), "upstream addresses must not reach the page");

    step("Overview matches the API");
    await go("Overview");
    await see("Service health");
    await until(async () => (await page.getByText("Collecting readings").count()) === 0, "a traffic chart", 20_000);
    await noOverflow("Overview");
    await shot("overview", { fullPage: true });
    await button("Use light theme").click();
    await shot("overview-light", { fullPage: true });
    await button("Use dark theme").click();
    await page.getByRole("button", { name: "Table" }).first().click();
    await page.getByRole("columnheader", { name: "Completed" }).waitFor();
    await button("Collapse sidebar").click();
    await button("Expand sidebar").click();
    await go("Monitoring and docs");
    await see("Swagger UI");
    await shot("docs", { fullPage: true });

    step("A service list without caching gives an empty state");
    await page.route("**/admin/analytics/services", async (route) => {
      const reply = await route.fetch();
      const body = await reply.json();
      body.services.forEach((service) => (service.cache = null));
      await route.fulfill({ response: reply, json: body });
    });
    await go("Cache");
    await see("No service has caching enabled");
    await page.unroute("**/admin/analytics/services");

    step("Narrow screens keep every page within the viewport");
    await page.setViewportSize({ width: 390, height: 844 });
    for (const title of ["Overview", "Services", "Upstream health", "API playground", "Rate limiting", "Cache", "Monitoring and docs"]) {
      await button("Open menu").click();
      await go(title);
      await page.getByRole("heading", { level: 1, name: title }).waitFor();
      await page.waitForTimeout(400);
      await noOverflow(`${title} at 390px`);
      if (title === "Overview") await shot("overview-mobile");
    }
    await page.setViewportSize({ width: 1440, height: 900 });

    step("Sample data mode reads nothing from the gateway");
    await go("Overview");
    await page.getByText("Sample data", { exact: true }).first().click();
    await see("Every figure and response here is invented");
    await see("Version sample");
    const before = calls.length;
    await until(async () => (await page.getByText("Collecting readings").count()) === 0, "a sample traffic chart");
    await shot("overview-sample", { fullPage: true });
    await go("API playground");
    await button("Send request").click();
    await see("Simulated response. No request was sent.");
    await go("Rate limiting");
    await button("Send burst").click();
    await see("The first rejection was request");
    await go("Cache");
    await button("Invalidate").click();
    await button("Clear cache").click();
    await see("Simulated: cleared");
    assert.deepEqual(calls.slice(before).filter((call) => /\/(admin|proxy|metrics|health)/.test(call)), []);
    await page.getByText("Live", { exact: true }).click();

    step("Keys are never stored and are gone after a reload");
    const stored = await page.evaluate(() => JSON.stringify([{ ...localStorage }, { ...sessionStorage }, document.cookie]));
    assert.ok(!stored.includes("gf_"), "browser storage must contain no GateForge API keys");
    await page.reload();
    await go("Overview");
    await see("Administrator key needed");

    step("A stopped gateway is reported, keeping the last reading");
    await connect(admin.api_key, caller.api_key);
    await see("Service health");
    await stop(gateway);
    await see("Cannot reach the gateway");
    await see("Showing the last successful reading");
    await see("The latest reading failed");
    assert.equal(await page.getByText("Ready", { exact: true }).count(), 0);
    await shot("gateway-down");
    await context.close();

    step("The public demo build works from a sub-path and makes no API calls");
    const site = await mkdtemp(join(tmpdir(), "gateforge-site-"));
    try {
      const built = join(frontend, "dist-demo");
      const assets = new Set(["/GateForge/"]);
      for (const file of await readdir(built, { recursive: true, withFileTypes: true })) {
        if (!file.isFile()) continue;
        const path = join(file.parentPath, file.name);
        assets.add(`/GateForge/${relative(built, path)}`);
        if (/\.(html|js|css)$/.test(file.name)) {
          assert.ok(!/gf_[0-9a-f]{16}_[A-Za-z0-9_-]{43}/.test(await readFile(path, "utf8")), "demo bundle has no API keys");
        }
      }
      await cp(built, join(site, "GateForge"), { recursive: true });
      const host = await staticHost(site);
      const visitor = await browser.newContext({ viewport: { width: 1280, height: 800 } });
      const demo = await visitor.newPage();
      const requested = [];
      demo.on("request", (request) => requested.push({ url: new URL(request.url()), kind: request.resourceType() }));
      const sockets = [];
      demo.on("websocket", (socket) => sockets.push(new URL(socket.url()).origin));
      demo.on("pageerror", (error) => problems.push(`demo page error: ${error.message}`));
      demo.on("console", (message) => message.type() === "error" && problems.push(`demo: ${message.text()}`));
      await demo.goto(`${host}/GateForge/`);
      await demo.getByText("Sample data only").waitFor();
      await demo.getByText("Service health").first().waitFor();
      assert.equal(await demo.getByRole("button", { name: /Keys/ }).count(), 0);
      assert.equal(await demo.locator('input[type="password"]').count(), 0);
      await demo.getByRole("link", { name: "API playground" }).click();
      await demo.getByRole("button", { name: "Send request" }).click();
      await demo.getByText("Simulated response. No request was sent.").waitFor();
      assert.ok(requested.every(({ url, kind }) => url.origin === host && assets.has(url.pathname)
        && !["fetch", "xhr", "eventsource"].includes(kind)), "demo loads only its static assets from its own origin");
      assert.deepEqual(sockets, []);
      await visitor.close();
    } finally {
      await rm(site, { recursive: true, force: true });
    }
  } finally {
    await browser.close();
  }

  assert.deepEqual(problems, []);
  console.log("Dashboard end-to-end checks passed");
}

try {
  await main();
} catch (error) {
  for (const child of children) if (child.log) console.error(`--- ${child.spawnargs.slice(1, 4).join(" ")}\n${child.log}`);
  throw error;
} finally {
  await Promise.all(children.map(stop));
  for (const server of servers) server.close();
}
