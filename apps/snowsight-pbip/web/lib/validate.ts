// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";

export const MODES = ["import", "directQuery", "dual", "composite"] as const;
export type Mode = (typeof MODES)[number];

const IDENT = /^[A-Za-z_][A-Za-z0-9_$]*$/;
const QUOTED = /^"([^"]|"")+"$/;

export function isIdentifier(part: string): boolean {
  return IDENT.test(part) || QUOTED.test(part);
}

/** A fully qualified name: three dot-separated identifiers, plain or double-quoted. */
export function parseViewFqn(value: unknown): string {
  if (typeof value !== "string" || value.length > 400) {
    throw new AppError(400, "BAD_REQUEST", "view must be a fully qualified name.");
  }
  const parts: string[] = [];
  let rest = value;
  while (rest.length > 0) {
    const m = rest.startsWith('"') ? /^"(?:[^"]|"")+"/.exec(rest) : /^[^.]+/.exec(rest);
    if (!m) break;
    parts.push(m[0]);
    rest = rest.slice(m[0].length);
    if (rest.startsWith(".")) rest = rest.slice(1);
    else if (rest.length > 0) break;
  }
  if (rest.length > 0 || parts.length !== 3 || !parts.every(isIdentifier)) {
    throw new AppError(400, "BAD_REQUEST", "view must be DATABASE.SCHEMA.VIEW.");
  }
  return parts.join(".");
}

export function parseMode(value: unknown): Mode {
  if (value === undefined || value === null) return "directQuery";
  if (typeof value === "string" && (MODES as readonly string[]).includes(value)) return value as Mode;
  throw new AppError(400, "BAD_REQUEST", "mode must be one of " + MODES.join(", ") + ".");
}

export function parseExpiry(value: unknown): number {
  if (value === undefined || value === null) return 3600;
  if (typeof value === "number" && Number.isInteger(value) && value >= 60 && value <= 604800) return value;
  throw new AppError(400, "BAD_REQUEST", "expirationSeconds must be an integer from 60 to 604800.");
}
