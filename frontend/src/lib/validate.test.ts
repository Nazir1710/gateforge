import { describe, expect, it } from "vitest";

import { parseHeaders, pathError, proxyUrl, serviceError } from "./validate";

describe("destination", () => {
  it.each(["https://evil.example", "//evil.example", "demo/../admin", "a b", "", "demo?x", ".."])(
    "refuses %j as a service", (service) => {
      expect(serviceError(service)).not.toBeNull();
      expect(() => proxyUrl({ service, path: "echo", query: "" })).toThrow();
    });

  it.each(["/abs", "//evil.example/x", "../admin/cache", "a/./b", "a\\b", "%2e%2e/admin", "a;b", "a?b", "a#b", "a\nb"])(
    "refuses %j as a path", (path) => {
      expect(pathError(path)).not.toBeNull();
      expect(() => proxyUrl({ service: "demo", path, query: "" })).toThrow();
    });

  it.each(["a", "constructor", "__proto__", "toString", "-", "a".repeat(64), "a".repeat(65), "a".repeat(2000)])(
    "accepts %j as the gateway does", (service) => {
      expect(serviceError(service)).toBeNull();
      expect(proxyUrl({ service, path: "echo", query: "" })).toBe(`/proxy/${service}/echo`);
    });

  it.each(["demo\n", "d.mo", "caf\u00e9", `${"a".repeat(65)}!`])("still refuses %j", (service) => {
    expect(serviceError(service)).not.toBeNull();
  });

  it("always builds a same-origin proxy path", () => {
    const url = proxyUrl({ service: "demo", path: "https://evil.example/a b", query: "q=a&b=#x" });
    expect(url.startsWith("/proxy/demo/https%3A/")).toBe(true);
    const resolved = new URL(url, "http://dashboard.test");
    expect(resolved.origin).toBe("http://dashboard.test");
    expect(resolved.hash).toBe("");
  });
});

describe("parseHeaders", () => {
  it("reads one header per line", () => {
    expect(parseHeaders("Accept: application/json\n\nAuthorization: Bearer a:b")).toEqual({
      headers: [["Accept", "application/json"], ["Authorization", "Bearer a:b"]], error: null,
    });
  });

  it.each(["X-API-Key: abc", "x-api-key: abc", "Host: evil", "Cookie: a=b", "X-Forwarded-For: 1.2.3.4",
    "Sec-Fetch-Mode: x", "Proxy-Authorization: x", "no colon", ": empty", "Bad Name: x", "X: caf\u00e9"])(
    "refuses %j", (line) => {
      expect(parseHeaders(line).error).not.toBeNull();
      expect(parseHeaders(line).headers).toEqual([]);
    });
});
