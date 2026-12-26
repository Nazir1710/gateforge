import assert from "node:assert/strict";
import { cp, mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, extname, join, relative } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright-core";

const frontend = dirname(dirname(fileURLToPath(import.meta.url)));

/** Serve the artifact from its project path without a backend, as Pages would. */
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
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  return server;
}

export async function checkDemo(browser) {
  const problems = [];
  let origin;
  let visitor;
  console.log("The public demo build works from a sub-path and makes no API calls");
  const site = await mkdtemp(join(tmpdir(), "gateforge-site-"));
  try {
    const built = join(frontend, "dist-demo");
    const assets = new Set(["/gateforge/"]);
    for (const file of await readdir(built, { recursive: true, withFileTypes: true })) {
      if (!file.isFile()) continue;
      const path = join(file.parentPath, file.name);
      assets.add(`/gateforge/${relative(built, path)}`);
      if (/\.(html|js|css)$/.test(file.name)) {
        assert.ok(!/gf_[0-9a-f]{16}_[A-Za-z0-9_-]{43}/.test(await readFile(path, "utf8")), "demo bundle has no API keys");
      }
    }
    await cp(built, join(site, "gateforge"), { recursive: true });
    origin = await staticHost(site);
    const host = `http://127.0.0.1:${origin.address().port}`;
    visitor = await browser.newContext({ viewport: { width: 1280, height: 800 } });
    const demo = await visitor.newPage();
    const requested = [];
    demo.on("request", (request) => requested.push({ url: new URL(request.url()), kind: request.resourceType() }));
    const sockets = [];
    demo.on("websocket", (socket) => sockets.push(new URL(socket.url()).origin));
    demo.on("pageerror", (error) => problems.push(`demo page error: ${error.message}`));
    demo.on("console", (message) => message.type() === "error" && problems.push(`demo: ${message.text()}`));
    await demo.goto(`${host}/gateforge/`);
    await demo.getByText("Sample data only").waitFor();
    await demo.getByText("Service health").first().waitFor();
    assert.equal(await demo.getByRole("button", { name: /Keys/ }).count(), 0);
    assert.equal(await demo.locator('input[type="password"]').count(), 0);
    await demo.getByRole("link", { name: "API playground" }).click();
    assert.equal(new URL(demo.url()).pathname, "/gateforge/");
    await demo.reload();
    const send = () => demo.getByRole("button", { name: "Send request" }).click();
    const expectMiss = () => demo.getByText("Not in the cache.", { exact: false }).waitFor();
    await send();
    await demo.getByText("Simulated response. No request was sent.").waitFor();
    await expectMiss();
    await send();
    await demo.getByText("Answered from the cache", { exact: false }).waitFor();
    await demo.getByRole("link", { name: "Cache", exact: true }).click();
    await demo.getByRole("button", { name: "Invalidate" }).click();
    await demo.getByRole("button", { name: "Clear cache" }).click();
    await demo.getByText("Simulated: cleared the sample cache of catalog.").waitFor();
    await demo.getByRole("link", { name: "API playground" }).click();
    await send();
    await expectMiss();
    assert.ok(requested.every(({ url, kind }) => url.origin === host && assets.has(url.pathname)
      && !["fetch", "xhr", "eventsource"].includes(kind)), "demo loads only its static assets from its own origin");
    assert.deepEqual(sockets, []);
    assert.deepEqual(problems, []);
  } finally {
    await visitor?.close();
    if (origin) await new Promise((resolve) => origin.close(resolve));
    await rm(site, { recursive: true, force: true });
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url) === process.argv[1]) {
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    await checkDemo(browser);
  } finally {
    await browser.close();
  }
}
