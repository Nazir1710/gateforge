import { describe, expect, it, vi } from "vitest";

import type { ProxyRequest, ProxyResult } from "../api/source";
import { MODEL_FIELDS } from "../api/types";
import { DEMO_CACHE_TTL, DEMO_QUOTA, DemoSource } from "./source";

const header = (result: ProxyResult, name: string) => result.headers.find(([key]) => key === name)?.[1];
const get = (service: string, extra: Partial<ProxyRequest> = {}): ProxyRequest =>
  ({ service, method: "GET", path: "echo", query: "", headers: [], body: "", ...extra });

function clocked() {
  let now = 1_000_000;
  return { source: new DemoSource(() => now, 0), advance: (seconds: number) => (now += seconds * 1000) };
}

describe("DemoSource", () => {
  it("never touches the network", async () => {
    const spy = vi.fn();
    vi.stubGlobal("fetch", spy);
    const { source } = clocked();
    await source.snapshot();
    expect((await source.send(get("catalog"))).simulated).toBe(true);
    await source.invalidate("catalog");
    expect(spy).not.toHaveBeenCalled();
    vi.unstubAllGlobals();
  });

  it("returns the same shape as the live analytics, marked as sample", async () => {
    const { overview, services } = await clocked().source.snapshot();
    expect(Object.keys(overview).sort()).toEqual(Object.keys(MODEL_FIELDS.Overview).sort());
    expect(Object.keys(services[0]!).sort()).toEqual(Object.keys(MODEL_FIELDS.ServiceSnapshot).sort());
    expect(Object.keys(services[0]!.upstreams[0]!).sort()).toEqual(Object.keys(MODEL_FIELDS.BackendSnapshot).sort());
    expect(overview.version).toBe("sample");
  });

  it("misses, hits, expires and is cleared by writes and invalidation", async () => {
    const { source, advance } = clocked();
    const status = async (request = get("catalog")) => header(await source.send(request), "x-gateforge-cache");
    expect(await status()).toBe("MISS");
    expect(await status()).toBe("HIT");
    advance(DEMO_CACHE_TTL + 1);
    expect(await status()).toBe("MISS");
    expect(await status(get("catalog", { method: "POST" }))).toBe("BYPASS");
    expect(await status()).toBe("MISS");
    await source.invalidate("catalog");
    expect(await status()).toBe("MISS");
    expect(await status(get("catalog", { headers: [["Authorization", "x"]] }))).toBe("BYPASS");
  });

  it("limits after the burst, refills, and counts what happened", async () => {
    const { source, advance } = clocked();
    const before = (await source.snapshot()).overview.rate_limit;
    const results: ProxyResult[] = [];
    for (let index = 0; index <= DEMO_QUOTA.capacity; index++) results.push(await source.send(get("orders")));
    const last = results.at(-1)!;
    expect(results.slice(0, -1).every((item) => item.status === 200)).toBe(true);
    expect(last.status).toBe(429);
    expect(header(last, "retry-after")).toBe("1");
    const after = (await source.snapshot()).overview.rate_limit;
    expect(after.allowed - before.allowed).toBe(DEMO_QUOTA.capacity);
    expect(after.rejected - before.rejected).toBe(1);
    advance(2);
    expect((await source.send(get("orders"))).status).toBe(200);
  });

  it.each(["constructor", "__proto__", "toString", "hasOwnProperty"])("does not mistake %s for a sample service", async (name) => {
    const { source } = clocked();
    await expect(source.send(get(name))).rejects.toThrow("sample has only");
    await expect(source.invalidate(name)).rejects.toThrow("no cache");
  });

  it("is restricted to its sample services and methods", async () => {
    const { source } = clocked();
    await expect(source.send(get("internal"))).rejects.toThrow("sample has only");
    await expect(source.send(get("catalog", { method: "DELETE" }))).rejects.toThrow("GET and POST");
    await expect(source.invalidate("orders")).rejects.toThrow("no cache");
  });
});
