import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "./client";
import { LiveSource } from "./live";
import type { ProxyRequest } from "./source";
import { DemoSource } from "../demo/source";

const KEYS = { admin: "admin-key", proxy: "proxy-key" };
const signal = new AbortController().signal;
const request: ProxyRequest = { service: "demo", method: "GET", path: "echo", query: "", headers: [], body: "" };

function respond(...replies: (Response | Error)[]) {
  const spy = vi.fn<typeof fetch>(async () => {
    const reply = replies.shift() ?? new Error("no reply");
    if (reply instanceof Error) throw reply;
    return reply;
  });
  vi.stubGlobal("fetch", spy);
  return spy;
}

const FROM_GATEWAY = { "X-Request-ID": "00000000-0000-4000-8000-000000000000" };
const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: FROM_GATEWAY });
const failure = async (promise: Promise<unknown>) => {
  const error = await promise.then(() => null, (reason: unknown) => reason);
  expect(error).toBeInstanceOf(ApiError);
  return error as ApiError;
};

afterEach(() => vi.unstubAllGlobals());

describe("statistics", () => {
  it.each([
    [401, "unauthorized"],
    [403, "forbidden"],
    [500, "http"],
  ])("maps a %i reply and stops after one request", async (status, kind) => {
    const spy = respond(json({ detail: "nope" }, status));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe(kind);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("reports an unreachable gateway", async () => {
    respond(new TypeError("refused"));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("network");
  });

  it("does not attribute a forwarding server's error to the gateway", async () => {
    respond(new Response("", { status: 500 }), new Response("bad gateway", { status: 502 }));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("network");
    expect((await failure(new LiveSource(KEYS).send(request, signal))).kind).toBe("network");
  });

  it("refuses an unknown schema version or a non-JSON reply", async () => {
    respond(json({ schema_version: 2 }));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("contract");
    respond(new Response("<!doctype html>"));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("contract");
  });

  it("rejects malformed or incomplete versioned models before using them", async () => {
    const sample = await new DemoSource(Date.now, 0).snapshot();
    for (const overview of [null, { schema_version: 1 }, { ...sample.overview, ready: "yes" },
                            { ...sample.overview, incoming_requests: -1 }]) {
      const spy = respond(json(overview));
      expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("contract");
      expect(spy).toHaveBeenCalledTimes(1);
    }
    const [service] = sample.services;
    respond(json(sample.overview), json({ schema_version: 1, scope: "worker", services: [
      { ...service, upstreams: [{ id: "backend-1", healthy: 1 }] },
    ] }), new Response(""));
    expect((await failure(new LiveSource(KEYS).snapshot(signal))).kind).toBe("contract");
  });

  it("sends nothing without a key", async () => {
    const spy = respond();
    await failure(new LiveSource({ admin: "", proxy: "" }).snapshot(signal));
    await failure(new LiveSource({ admin: "", proxy: "" }).send(request, signal));
    expect(spy).not.toHaveBeenCalled();
  });

  it("uses the admin key only for admin calls, without cookies or redirects", async () => {
    const spy = respond(new Response(null, { status: 204 }));
    await new LiveSource(KEYS).invalidate("demo");
    const [path, init] = spy.mock.calls[0]!;
    expect(path).toBe("/admin/cache/demo");
    expect(init).toMatchObject({ method: "DELETE", credentials: "omit", redirect: "error", headers: { "X-API-Key": "admin-key" } });
  });
});

describe("playground requests", () => {
  const sent = (spy: ReturnType<typeof respond>) => {
    const [url, init] = spy.mock.calls[0]!;
    return { url, init: init!, headers: init!.headers as Headers };
  };

  it("uses the proxy key, a relative URL and headers that keep the gateway cache usable", async () => {
    const spy = respond(json({ ok: true }));
    const result = await new LiveSource(KEYS).send(request, signal);
    const { url, init, headers } = sent(spy);
    expect(url).toBe("/proxy/demo/echo");
    expect(init).toMatchObject({ credentials: "omit", redirect: "manual", body: null });
    expect(headers.get("x-api-key")).toBe("proxy-key");
    expect(headers.get("cache-control")).toBe("max-age=86400");
    expect(headers.get("pragma")).toBe("gateforge-dashboard");
    expect(result).toMatchObject({ status: 200, simulated: false, truncated: false, body: '{"ok":true}' });
  });

  it("keeps the caller's Cache-Control and drops a body on GET", async () => {
    const spy = respond(json({}));
    await new LiveSource(KEYS).send({ ...request, headers: [["Cache-Control", "no-cache"]], body: "x" }, signal);
    expect(sent(spy).headers.get("cache-control")).toBe("no-cache");
    expect(sent(spy).init.body).toBeNull();
  });

  it("returns error statuses as results", async () => {
    respond(new Response('{"detail":"Rate limit exceeded"}', { status: 429, headers: { "Retry-After": "2" } }));
    const result = await new LiveSource(KEYS).send(request, signal);
    expect(result.status).toBe(429);
    expect(result.headers).toContainEqual(["retry-after", "2"]);
  });

  it("stops consuming the response once the preview limit is reached", async () => {
    const cancel = vi.fn();
    const body = new ReadableStream<Uint8Array>({
      start(controller) { controller.enqueue(new TextEncoder().encode("a".repeat(105_000))); },
      cancel,
    });
    respond(new Response(body));
    const result = await new LiveSource(KEYS).send(request, signal);
    expect(result.truncated).toBe(true);
    expect(result.body).toHaveLength(100_000);
    expect(cancel).toHaveBeenCalledOnce();
  });
});
