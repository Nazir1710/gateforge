/** Same-origin calls to the gateway. No cookies, no stored credentials. */

export type ErrorKind = "network" | "unauthorized" | "forbidden" | "http" | "contract";

export class ApiError extends Error {
  readonly kind: ErrorKind;
  readonly status: number | undefined;

  constructor(kind: ErrorKind, message: string, status?: number) {
    super(message);
    this.name = "ApiError";
    this.kind = kind;
    this.status = status;
  }
}

export const TIMEOUT_MS = 20_000;

export interface CallOptions {
  method?: string;
  key?: string;
  signal?: AbortSignal | undefined;
  /** Error statuses whose body is still the expected answer. */
  accept?: number[];
}

export async function call(path: string, options: CallOptions = {}): Promise<Response> {
  const { method = "GET", key, signal, accept = [] } = options;
  const timeout = AbortSignal.timeout(TIMEOUT_MS);
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: key ? { "X-API-Key": key } : {},
      // Cookies from other local applications must never travel to the gateway or an upstream.
      credentials: "omit",
      redirect: "error",
      referrerPolicy: "no-referrer",
      cache: "no-store",
      signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
    });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw new ApiError("network", "The gateway cannot be reached");
  }
  if (response.ok || accept.includes(response.status)) return response;
  assertFromGateway(response);

  const detail = await readDetail(response);
  if (response.status === 401) throw new ApiError("unauthorized", "The gateway rejected this key", 401);
  if (response.status === 403) throw new ApiError("forbidden", detail ?? "This key is not permitted", 403);
  throw new ApiError("http", detail ?? `The gateway answered ${response.status}`, response.status);
}

/**
 * GateForge stamps X-Request-ID on its replies. A server error without one came from
 * whatever forwards to it (dev server, reverse proxy), usually because it is down.
 */
export function assertFromGateway(response: Response): void {
  if (response.status >= 500 && !response.headers.has("x-request-id")) {
    throw new ApiError("network", `The gateway cannot be reached (HTTP ${response.status})`, response.status);
  }
}

async function readDetail(response: Response): Promise<string | undefined> {
  try {
    const body: unknown = await response.json();
    if (body && typeof body === "object" && "detail" in body && typeof body.detail === "string") {
      return body.detail;
    }
  } catch {
    // Not a gateway error body.
  }
  return undefined;
}

export async function getJson<T>(path: string, options: CallOptions = {}): Promise<T> {
  const response = await call(path, options);
  try {
    return (await response.json()) as T;
  } catch {
    throw new ApiError("contract", `${path} did not return JSON. Is this origin a GateForge gateway?`);
  }
}

/** Analytics models are versioned; refuse to guess at a shape this build does not know. */
export async function getVersioned<T>(path: string, options: CallOptions, validate: (value: unknown) => value is T): Promise<T> {
  const body = await getJson<unknown>(path, options);
  if (!validate(body)) {
    throw new ApiError("contract", `${path} returned an unsupported response shape`);
  }
  return body;
}
