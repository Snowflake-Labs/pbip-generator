// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";
import type { Mode } from "./validate";
import type { SnowflakeClient } from "./snowflake";

export interface ViewSummary {
  name: string;
  database: string;
  schema: string;
  fqn: string;
}

export async function listViews(client: SnowflakeClient): Promise<ViewSummary[]> {
  const rows = await client.query("SHOW SEMANTIC VIEWS IN ACCOUNT");
  return rows
    .map((r) => {
      const name = String(r["name"] ?? "");
      const database = String(r["database_name"] ?? "");
      const schema = String(r["schema_name"] ?? "");
      return { name, database, schema, fqn: [database, schema, name].join(".") };
    })
    .filter((v) => v.name && v.database && v.schema)
    .sort((a, b) => a.fqn.localeCompare(b.fqn));
}

export interface WarehouseSummary {
  name: string;
  size: string;
  state: string;
}

/** The warehouses this role can see, and the session's current one (empty when none is set). */
export async function listWarehouses(client: SnowflakeClient): Promise<{ warehouses: WarehouseSummary[]; current: string }> {
  const [rows, current] = await Promise.all([client.query("SHOW WAREHOUSES"), client.query("SELECT CURRENT_WAREHOUSE() AS W")]);
  const warehouses = rows
    .map((r) => ({ name: String(r["name"] ?? ""), size: String(r["size"] ?? ""), state: String(r["state"] ?? "") }))
    .filter((w) => w.name)
    .sort((a, b) => a.name.localeCompare(b.name));
  return { warehouses, current: String(current[0]?.["W"] ?? "") };
}

export interface Diagnostic {
  code: string;
  severity: string;
  subject: string;
  message: string;
  detail: string;
  remedy: string;
}

export interface Preview {
  name: string;
  files: Record<string, number>;
  diagnostics: Diagnostic[];
  partitions: { server: string; warehouse: string }[];
  tables?: { name: string; mode: string }[];
}

const OVERLAY_MARKER = "the overlay does not fit the model:";

/** The procedures raise a Python ValueError for config errors; show the PBIGEN lines, not the traceback. */
async function callProcedure(client: SnowflakeClient, sql: string, binds: unknown[]) {
  try {
    return await client.query(sql, binds);
  } catch (e) {
    const at = e instanceof Error ? e.message.indexOf(OVERLAY_MARKER) : -1;
    if (at < 0) throw e;
    const lines = (e as Error).message
      .slice(at + OVERLAY_MARKER.length)
      .split("\n")
      .map((l) => l.trim())
      .filter((l) => l.startsWith("[PBIGEN"));
    const detail = lines.length ? lines.join(" ") : "See the storage settings.";
    throw new AppError(
      422,
      "OVERLAY",
      "These storage modes do not fit the model. " + detail.replace(/\.?$/, ".") + " Make one side Dual, give both the same mode, or tick Allow limited relationships.",
    );
  }
}

function firstValue(rows: Record<string, unknown>[]): unknown {
  const row = rows[0];
  if (!row) throw new AppError(502, "SNOWFLAKE", "The procedure returned nothing.");
  return Object.values(row)[0];
}

export async function previewView(
  client: SnowflakeClient,
  schema: string,
  fqn: string,
  mode: Mode,
  config: string | null = null,
): Promise<Preview> {
  const rows = await callProcedure(client, "CALL " + schema + ".PREVIEW_PBIP_FROM_SEMANTIC_VIEW(?, ?, PARSE_JSON(?))", [fqn, mode, config]);
  const value = firstValue(rows);
  const parsed = (typeof value === "string" ? JSON.parse(value) : value) as Preview;
  return parsed;
}

export async function exportView(
  client: SnowflakeClient,
  schema: string,
  fqn: string,
  mode: Mode,
  expirationSeconds: number,
  config: string | null = null,
): Promise<{ url: string; expiresInSeconds: number }> {
  const rows = await callProcedure(
    client,
    "CALL " + schema + ".EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(?, ?, ?, PARSE_JSON(?))",
    [fqn, mode, expirationSeconds, config],
  );
  const url = firstValue(rows);
  if (typeof url !== "string" || !url.startsWith("https://")) {
    throw new AppError(502, "SNOWFLAKE", "The export did not return a download URL.");
  }
  return { url, expiresInSeconds: expirationSeconds };
}
