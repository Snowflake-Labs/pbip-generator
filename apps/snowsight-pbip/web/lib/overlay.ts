// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";

export const TABLE_MODES = ["import", "directQuery", "dual"] as const;
export type TableMode = (typeof TABLE_MODES)[number];

export interface Overrides {
  tables: Record<string, TableMode>;
  allowLimitedRelationships: boolean;
}

const MAX_TABLES = 200;
// Overlay keys are glob patterns on the Python side; a table name must never be one.
// eslint-disable-next-line no-control-regex -- control characters are exactly what is rejected
const TABLE_NAME = /^[^\u0000-\u001f*?[\]]{1,128}$/;

function bad(message: string): AppError {
  return new AppError(400, "BAD_REQUEST", message);
}

/** Validates the `overrides` request field and returns the CONFIG overlay as JSON, or null for none. */
export function parseOverrides(value: unknown): string | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== "object" || Array.isArray(value)) throw bad("overrides must be an object.");
  const input = value as Record<string, unknown>;
  const rawTables = input.tables ?? {};
  if (typeof rawTables !== "object" || rawTables === null || Array.isArray(rawTables)) {
    throw bad("overrides.tables must be an object.");
  }
  const entries = Object.entries(rawTables as Record<string, unknown>);
  if (entries.length > MAX_TABLES) throw bad("overrides.tables has too many entries.");
  const tables: Record<string, string> = {};
  for (const [name, mode] of entries) {
    if (!TABLE_NAME.test(name)) throw bad("overrides.tables has an invalid table name.");
    if (typeof mode !== "string" || !(TABLE_MODES as readonly string[]).includes(mode)) {
      throw bad("overrides.tables modes must be one of " + TABLE_MODES.join(", ") + ".");
    }
    tables[name] = mode;
  }
  const allow = input.allowLimitedRelationships;
  if (allow !== undefined && typeof allow !== "boolean") throw bad("overrides.allowLimitedRelationships must be a boolean.");
  if (entries.length === 0 && !allow) return null;
  const storage: Record<string, unknown> = { tables };
  if (allow) storage.allow_limited_relationships = true;
  return JSON.stringify({ version: 1, storage });
}
