import type { CacheCounters } from "../api/types";

export const count = (value: number) => value.toLocaleString("en-US");

export function duration(seconds: number): string {
  if (seconds < 0.001) return "<1 ms";
  if (seconds < 1) return `${Math.round(seconds * 1000)} ms`;
  return `${Number(seconds.toFixed(seconds < 10 ? 2 : 1))} s`;
}

export function latency(estimate: { seconds: number; atLeast: boolean } | null): string {
  if (!estimate) return "—";
  return `${estimate.atLeast ? ">" : ""}${duration(estimate.seconds)}`;
}

export function uptime(seconds: number): string {
  const total = Math.floor(seconds);
  const days = Math.floor(total / 86400);
  const hours = Math.floor((total % 86400) / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (days) return `${days} d ${hours} h`;
  if (hours) return `${hours} h ${minutes} m`;
  if (minutes) return `${minutes} m ${total % 60} s`;
  return `${total} s`;
}

export function percent(part: number, whole: number): string {
  return whole > 0 ? `${((100 * part) / whole).toFixed(1)}%` : "—";
}

/** Hits over lookups. Bypasses never consulted the cache, so they are left out. */
export const hitRatio = (cache: CacheCounters) => percent(cache.hits, cache.hits + cache.misses);
