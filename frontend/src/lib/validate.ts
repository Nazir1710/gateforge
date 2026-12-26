/** Input checks for the playground. The gateway enforces its own rules regardless. */
import type { ProxyRequest } from "../api/source";

export const MAX_BODY_CHARS = 64 * 1024;
// The gateway's own rule (SERVICE_NAME in gateforge/config.py), which sets no length limit.
const SERVICE = /^[A-Za-z0-9_-]+$/;
const HEADER_NAME = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
const HEADER_VALUE = /^[\t\x20-\x7e]*$/;
// Characters the gateway refuses in a decoded path, plus those that would change the URL's meaning.
// eslint-disable-next-line no-control-regex
const BAD_PATH = /[\\%;?#\x00-\x1f\x7f]/;
const BROWSER_OR_GATEWAY_OWNED = new Set([
  "accept-charset", "accept-encoding", "connection", "content-length", "cookie", "cookie2", "date", "dnt",
  "expect", "forwarded", "host", "keep-alive", "origin", "referer", "te", "trailer", "transfer-encoding",
  "upgrade", "via", "x-original-uri", "x-original-url", "x-real-ip", "x-rewrite-url",
]);

export function serviceError(service: string): string | null {
  return SERVICE.test(service) ? null : "Use a service name: letters, digits, underscores or hyphens";
}

export function pathError(path: string): string | null {
  if (path.startsWith("/")) return "Give a path relative to the service, without a leading slash";
  if (BAD_PATH.test(path)) return "The path cannot contain \\ % ; ? # or control characters. Put the query in its own field";
  if (path.split("/").some((part) => part === "." || part === "..")) return "Dot segments are not allowed";
  return null;
}

export function parseHeaders(text: string): { headers: [string, string][]; error: string | null } {
  const headers: [string, string][] = [];
  for (const line of text.split("\n")) {
    if (!line.trim()) continue;
    const colon = line.indexOf(":");
    const name = line.slice(0, colon).trim();
    const value = line.slice(colon + 1).trim();
    const lower = name.toLowerCase();
    if (colon < 1 || !HEADER_NAME.test(name)) return { headers: [], error: `Write each header as "Name: value"` };
    if (!HEADER_VALUE.test(value)) return { headers: [], error: `${name}: use printable ASCII only` };
    if (lower === "x-api-key") return { headers: [], error: "Enter the key in the connection settings, not here" };
    if (BROWSER_OR_GATEWAY_OWNED.has(lower) || /^(sec-|proxy-|x-forwarded-|access-control-)/.test(lower)) {
      return { headers: [], error: `${name} is set by the browser or removed by the gateway` };
    }
    headers.push([name, value]);
  }
  return { headers, error: null };
}

/** Always a same-origin /proxy path, so no input can choose another destination. */
export function proxyUrl(request: Pick<ProxyRequest, "service" | "path" | "query">): string {
  const invalid = serviceError(request.service) ?? pathError(request.path);
  if (invalid) throw new Error(invalid);
  const path = request.path.split("/").map(encodeURIComponent).join("/");
  const query = new URLSearchParams(request.query).toString();
  return `/proxy/${request.service}/${path}${query ? `?${query}` : ""}`;
}
