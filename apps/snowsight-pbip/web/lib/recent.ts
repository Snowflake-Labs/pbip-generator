// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

const KEY = "pbip:recent";
const MAX = 6;

export interface RecentView { fqn: string; at: number }

export function loadRecent(): RecentView[] {
  try {
    const v = JSON.parse(window.localStorage.getItem(KEY) ?? "[]") as RecentView[];
    return Array.isArray(v) ? v.filter((r) => typeof r?.fqn === "string").slice(0, MAX) : [];
  } catch {
    return [];
  }
}

export function pushRecent(fqn: string): void {
  if (!fqn) return;
  try {
    const next = [{ fqn, at: Date.now() }, ...loadRecent().filter((r) => r.fqn !== fqn)].slice(0, MAX);
    window.localStorage.setItem(KEY, JSON.stringify(next));
  } catch {
    /* storage unavailable: recents are a convenience only */
  }
}
