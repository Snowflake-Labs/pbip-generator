// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AsyncLocalStorage } from "node:async_hooks";

type Spans = Map<string, { dur: number; count: number }>;

const store = new AsyncLocalStorage<Spans>();

/** Adds `ms` to the named span of the current request, if there is one. */
export function record(name: string, ms: number): void {
  const spans = store.getStore();
  if (!spans) return;
  const s = spans.get(name) ?? { dur: 0, count: 0 };
  s.dur += ms;
  s.count += 1;
  spans.set(name, s);
}

/** Times `fn` under `name`; errors are timed too and rethrown. */
export async function span<T>(name: string, fn: () => Promise<T>): Promise<T> {
  const start = performance.now();
  try {
    return await fn();
  } finally {
    record(name, performance.now() - start);
  }
}

function header(spans: Spans, total: number): string {
  const parts = [...spans].map(([name, s]) => `${name};dur=${s.dur.toFixed(1)};desc="${s.count}x"`);
  parts.push(`total;dur=${total.toFixed(1)}`);
  return parts.join(", ");
}

/**
 * Wraps a route handler so its response carries a `Server-Timing` header (connect, sql, fabric, total),
 * visible in the browser's Network tab. `PBIPGEN_DEBUG_TIMING=1` also logs one line per request.
 */
export function timed<A extends unknown[]>(handler: (request: Request, ...rest: A) => Promise<Response>) {
  return async (request: Request, ...rest: A): Promise<Response> => {
    const spans: Spans = new Map();
    const start = performance.now();
    const response = await store.run(spans, () => handler(request, ...rest));
    const value = header(spans, performance.now() - start);
    try {
      response.headers.set("server-timing", value);
    } catch {
      /* immutable headers (a redirect, say): timing is best effort */
    }
    if (process.env.PBIPGEN_DEBUG_TIMING === "1") {
      console.info(`[timing] ${request.method} ${new URL(request.url).pathname} ${response.status} ${value}`);
    }
    return response;
  };
}
