// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { createHash } from "node:crypto";

type Entry = { value: Promise<unknown>; expiresAt: number };

const MAX = 500;
const entries: Map<string, Entry> = ((globalThis as { __pbipgenServerCache?: Map<string, Entry> }).__pbipgenServerCache ??= new Map());

/** A short, non-reversible key part for a credential, so cache keys never hold a token. */
export function scopeKey(secret: string): string {
  return createHash("sha256").update(secret).digest("hex").slice(0, 32);
}

/**
 * Returns the cached value for `key`, or runs `load` and caches its promise for `ttlMs`. Concurrent
 * callers share one load. A failed load is not cached. Keys must include who is asking (see `scopeKey`)
 * so results never cross roles or identities.
 */
export function cached<T>(key: string, ttlMs: number, load: () => Promise<T>): Promise<T> {
  const now = Date.now();
  const hit = entries.get(key);
  if (hit && hit.expiresAt > now) return hit.value as Promise<T>;
  const value = load();
  entries.set(key, { value, expiresAt: now + ttlMs });
  value.catch(() => { if (entries.get(key)?.value === value) entries.delete(key); });
  if (entries.size > MAX) {
    for (const [k, e] of entries) if (e.expiresAt <= now) entries.delete(k);
    while (entries.size > MAX) entries.delete(entries.keys().next().value as string);
  }
  return value;
}

/** Drops every entry whose key starts with `prefix` (everything when omitted). */
export function invalidateServer(prefix = ""): void {
  for (const k of [...entries.keys()]) if (k.startsWith(prefix)) entries.delete(k);
}
