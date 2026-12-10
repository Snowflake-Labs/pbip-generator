// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useReducer, useState } from "react";
import { api } from "./api";

/** How long a GET result is fresh. Older results are still shown, and refetched in the background. */
export const TTL = { list: 5 * 60_000, live: 15_000 } as const;

type Entry = { data?: unknown; at: number; inflight?: Promise<unknown> };

const store = new Map<string, Entry>();
const listeners = new Map<string, Set<() => void>>();

function notify(key: string): void {
  for (const l of listeners.get(key) ?? []) l();
}

/** The cached result for `key`, fresh or not. */
export function peek<T>(key: string): T | undefined {
  return store.get(key)?.data as T | undefined;
}

/**
 * GETs `key` (a same-origin API path), sharing one request between concurrent callers. A result younger
 * than `ttlMs` is returned without a request unless `force` is set. A failed request keeps the old result.
 */
export function fetchCached<T>(key: string, ttlMs: number, force = false, fetcher: () => Promise<T> = () => api<T>(key)): Promise<T> {
  const entry = store.get(key);
  if (entry?.inflight) return entry.inflight as Promise<T>;
  if (!force && entry && entry.data !== undefined && Date.now() - entry.at < ttlMs) return Promise.resolve(entry.data as T);
  const request = fetcher().then(
    (data) => {
      store.set(key, { data, at: Date.now() });
      notify(key);
      return data;
    },
    (error: unknown) => {
      const current = store.get(key);
      if (current?.inflight === request) store.set(key, { data: current.data, at: current.at });
      throw error;
    },
  );
  store.set(key, { data: entry?.data, at: entry?.at ?? 0, inflight: request });
  return request;
}

/** Marks every key starting with `prefix` stale; keys a mounted component shows are refetched now. */
export function invalidate(prefix: string): void {
  for (const [key, entry] of store) {
    if (!key.startsWith(prefix)) continue;
    entry.at = 0;
    if (!listeners.get(key)?.size) continue;
    // A request already in flight may have started before the change, so refetch after it settles.
    const settled = entry.inflight ? entry.inflight.catch(() => undefined) : Promise.resolve();
    settled.then(() => fetchCached(key, 0)).catch(() => undefined);
  }
}

/** Drops everything; for tests. */
export function clearCache(): void {
  store.clear();
}

/**
 * Stale-while-revalidate GET of `key` (null to fetch nothing). `data` is whatever is cached, shown at once,
 * while a stale result is refetched. `reload` refetches regardless of age.
 */
export function useCached<T>(key: string | null, ttlMs: number) {
  const [, rerender] = useReducer((n: number) => n + 1, 0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!key) return;
    const set = listeners.get(key) ?? new Set();
    listeners.set(key, set);
    set.add(rerender);
    setError(null);
    // A late failure for a key no longer shown must not mark the current one as failed.
    let live = true;
    fetchCached<T>(key, ttlMs).then(rerender, (e: Error) => { if (live) setError(e.message); });
    return () => {
      live = false;
      set.delete(rerender);
    };
  }, [key, ttlMs]);

  const reload = useCallback(() => {
    if (!key) return Promise.resolve();
    return fetchCached<T>(key, ttlMs, true).then(
      () => setError(null),
      (e: Error) => setError(e.message),
    );
  }, [key, ttlMs]);

  const data = key ? peek<T>(key) : undefined;
  return { data, error, loading: !!key && data === undefined && !error, reload };
}
