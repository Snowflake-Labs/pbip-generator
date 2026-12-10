// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export function relativeTime(when: string | number, now = Date.now()): string {
  const t = typeof when === "number" ? when : Date.parse(when);
  if (Number.isNaN(t)) return String(when);
  const s = Math.round((now - t) / 1000);
  if (s < 45) return "just now";
  const units: [number, string][] = [[60, "minute"], [3600, "hour"], [86400, "day"], [2592000, "month"], [31536000, "year"]];
  let value = Math.max(1, Math.round(s / 60)), unit = "minute";
  for (let i = 0; i < units.length; i++) {
    const [size, name] = units[i]!;
    if (s >= size) { value = Math.round(s / size); unit = name; }
  }
  return `${value} ${unit}${value === 1 ? "" : "s"} ago`;
}
