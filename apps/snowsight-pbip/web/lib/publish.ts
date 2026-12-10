// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";
import { FabricClient, FabricError } from "./fabric/client";
import { untracked, type Tracker } from "./jobs";
import type { Diagnostic } from "./service";
import type { SnowflakeClient } from "./snowflake";

type Obj = Record<string, unknown>;

export const MODEL_ID_PLACEHOLDER = "__MODEL_ID__";

export interface PublishPlan {
  name: string;
  report: Record<string, string>;
  created: boolean;
  aborted: boolean;
  parts: Record<string, string>;
  manifest: Obj;
  diagnostics: Diagnostic[];
  partitions: { server: string; warehouse: string }[];
  /** Each table's storage mode; absent from procedures deployed before it was added. */
  table_modes?: Record<string, string>;
}

export interface PublishRecord {
  manifest: Obj | null;
  version: number | null;
}

function table(schema: string): string {
  return schema + ".PBIPGEN_PUBLISH_RECORDS";
}

function asObject(value: unknown): Obj {
  const parsed = typeof value === "string" ? JSON.parse(value) : value;
  return (parsed ?? {}) as Obj;
}

function first(rows: Obj[]): unknown {
  const row = rows[0];
  if (!row) throw new AppError(502, "SNOWFLAKE", "The procedure returned nothing.");
  return Object.values(row)[0];
}

export async function readRecord(
  sf: SnowflakeClient,
  schema: string,
  workspace: string,
  item: string,
  type: string,
): Promise<PublishRecord> {
  const rows = await sf.query(
    "SELECT MANIFEST, VERSION FROM " + table(schema) + " WHERE WORKSPACE = ? AND ITEM_NAME = ? AND ITEM_TYPE = ?",
    [workspace, item, type],
  );
  const row = rows[0];
  if (!row) return { manifest: null, version: null };
  return { manifest: row["MANIFEST"] == null ? null : asObject(row["MANIFEST"]), version: Number(row["VERSION"]) };
}

/** Optimistic write: succeeds only if the row is still at `expected` (null: still absent). */
export async function writeRecord(
  sf: SnowflakeClient,
  schema: string,
  workspace: string,
  item: string,
  type: string,
  manifest: Obj,
  expected: number | null,
): Promise<void> {
  const text = JSON.stringify(manifest);
  const rows =
    expected === null
      ? await sf.query(
          "INSERT INTO " + table(schema) + " (WORKSPACE, ITEM_NAME, ITEM_TYPE, MANIFEST, VERSION, PUBLISHED_AT, PUBLISHED_BY) " +
            "SELECT ?, ?, ?, PARSE_JSON(?), 1, CURRENT_TIMESTAMP(), CURRENT_USER() " +
            "WHERE NOT EXISTS (SELECT 1 FROM " + table(schema) + " WHERE WORKSPACE = ? AND ITEM_NAME = ? AND ITEM_TYPE = ?)",
          [workspace, item, type, text, workspace, item, type],
        )
      : await sf.query(
          "UPDATE " + table(schema) + " SET MANIFEST = PARSE_JSON(?), VERSION = VERSION + 1, " +
            "PUBLISHED_AT = CURRENT_TIMESTAMP(), PUBLISHED_BY = CURRENT_USER() " +
            "WHERE WORKSPACE = ? AND ITEM_NAME = ? AND ITEM_TYPE = ? AND VERSION = ?",
          [text, workspace, item, type, expected],
        );
  const changed = Number(Object.values(rows[0] ?? {})[0] ?? 0);
  if (changed !== 1) {
    throw new AppError(409, "CONFLICT", "Someone else published this model since you planned. Plan again.");
  }
}

export interface PlanInput {
  view: string;
  workspace: string;
  modelName: string;
  mode: string;
  keepOrphans: boolean;
  respectEdits: boolean;
  config?: string | null;
}

export const PLAN_STAGES = [
  "Finding workspace",
  "Reading the model in Fabric",
  "Reading the publish record",
  "Building and comparing the model in Snowflake",
];

export const APPLY_STAGES = [
  "Planning",
  "Finding Snowflake connection",
  "Uploading model",
  "Saving publish record",
  "Binding to Snowflake connection",
  "Refreshing",
  "Publishing report",
];

export interface Planned {
  plan: PublishPlan;
  record: PublishRecord;
  workspaceId: string;
  modelId: string | null;
}

/** Import and Dual tables hold data, so they are empty until a refresh; DirectQuery tables are not. */
export function importedTables(plan: PublishPlan, mode: string): string[] {
  if (!plan.table_modes) return mode === "directQuery" ? [] : ["(all tables)"];
  return Object.entries(plan.table_modes).filter(([, m]) => m !== "directQuery").map(([t]) => t).sort();
}

export async function planPublish(
  sf: SnowflakeClient,
  fabric: FabricClient,
  schema: string,
  input: PlanInput,
  progress: Tracker = untracked,
): Promise<Planned> {
  // The Fabric reads and the record read are independent; only the procedure needs both.
  const fabricSide = (async () => {
    const ws = await progress.run("Finding workspace", () => fabric.workspace(input.workspace));
    const workspaceId = String(ws.id);
    return progress.run("Reading the model in Fabric", async () => {
      const existing = input.modelName ? await fabric.semanticModel(workspaceId, input.modelName) : null;
      const modelId = existing ? String(existing.id) : null;
      return { workspaceId, modelId, service: modelId ? await fabric.getDefinition(workspaceId, modelId) : null };
    });
  })();
  const recordSide = progress.run("Reading the publish record", () =>
    readRecord(sf, schema, input.workspace, input.modelName, "SemanticModel"));
  const [{ workspaceId, modelId, service }, record] = await Promise.all([fabricSide, recordSide]);
  const rows = await progress.run("Building and comparing the model in Snowflake", () => sf.query(
    "CALL " + schema + ".PLAN_FABRIC_PUBLISH(?, ?, PARSE_JSON(?), PARSE_JSON(?), ?, ?, ?, ?, PARSE_JSON(?))",
    [
      input.view,
      input.workspace,
      service ? JSON.stringify(service) : null,
      record.manifest ? JSON.stringify(record.manifest) : null,
      input.modelName || null,
      input.mode,
      input.keepOrphans,
      input.respectEdits,
      input.config ?? null,
    ],
  ));
  const plan = asObject(first(rows)) as unknown as PublishPlan;
  return { plan, record, workspaceId, modelId };
}

export interface ApplyInput extends PlanInput {
  bind: boolean;
  refresh: boolean;
  connectionId?: string;
  publishReport: boolean;
}

export interface ApplyResult {
  modelId: string;
  reportId: string | null;
  created: boolean;
  bound: boolean;
  refreshed: boolean;
  warnings: string[];
}

function pickConnectionSource(plan: PublishPlan): { server: string; warehouse: string } {
  if (plan.partitions.length !== 1) {
    throw new FabricError(
      "PBIGEN134",
      plan.name,
      "expected exactly one Snowflake server and warehouse in the model to bind; found " + plan.partitions.length,
    );
  }
  return plan.partitions[0]!;
}

export function repointReport(report: Record<string, string>, modelId: string): Record<string, string> {
  const out: Record<string, string> = { ...report };
  const raw = out["definition.pbir"];
  if (raw) {
    let text = Buffer.from(raw, "base64").toString("utf-8").split(MODEL_ID_PLACEHOLDER).join(modelId);
    try {
      const doc = JSON.parse(text) as { datasetReference?: { byConnection?: unknown } };
      if (doc.datasetReference?.byConnection) {
        // Fabric rejects the XMLA-style fields; it accepts only the model id in connectionString.
        doc.datasetReference = { byConnection: { connectionString: "semanticmodelid=" + modelId } };
        text = JSON.stringify(doc, null, 2);
      }
    } catch {
      // not JSON: keep the placeholder-substituted text
    }
    out["definition.pbir"] = Buffer.from(text, "utf-8").toString("base64");
  }
  return out;
}

/**
 * Uploads the planned model, then saves the record, binds (and refreshes) and publishes the report at
 * once: each needs only the model id. `planned` is a plan made moments ago for the same input; without
 * it the plan is made again.
 */
export async function applyPublish(
  sf: SnowflakeClient,
  fabric: FabricClient,
  schema: string,
  input: ApplyInput,
  progress: Tracker = untracked,
  planned?: Planned,
): Promise<ApplyResult> {
  if (planned) progress.skip("Planning");
  const { plan, record, workspaceId, modelId: existingId } = planned ?? (await progress.run("Planning", () => planPublish(sf, fabric, schema, input)));
  if (plan.aborted) throw new AppError(422, "PLAN_ABORTED", "The merge cannot proceed; resolve the listed conflicts first.");
  const name = plan.name;
  const warnings: string[] = [];

  let connection: Obj | null = null;
  if (input.bind) {
    connection = await progress.run("Finding Snowflake connection", () => {
      if (input.connectionId) return fabric.connection(input.connectionId);
      const src = pickConnectionSource(plan);
      return fabric.snowflakeConnection(src.server, src.warehouse);
    });
  } else {
    progress.skip("Finding Snowflake connection");
  }

  const modelId = await progress.run("Uploading model", async () => {
    if (existingId) {
      await fabric.updateDefinition(workspaceId, existingId, name, plan.parts);
      return existingId;
    }
    await fabric.create(workspaceId, name, plan.parts);
    const made = await fabric.semanticModel(workspaceId, name);
    if (!made) throw new FabricError("PBIGEN132", name, "the model was created but could not be found afterwards");
    return String(made.id);
  });

  const saving = progress.run("Saving publish record", async () => {
    const readBack = await fabric.getDefinition(workspaceId, modelId);
    const rows = await sf.query("CALL " + schema + ".REHASH_FABRIC_RECORD(PARSE_JSON(?), PARSE_JSON(?), ?)", [
      JSON.stringify(plan.manifest),
      JSON.stringify(readBack),
      name,
    ]);
    await writeRecord(sf, schema, input.workspace, name, "SemanticModel", asObject(first(rows)), record.version);
  }).catch((error: unknown) => {
    if (error instanceof AppError && error.code === "CONFLICT") throw error;
    warnings.push("The publish succeeded but its ownership record was not saved; the next republish will need a fresh baseline.");
  });

  const binding = (async () => {
    if (!connection) {
      progress.skip("Binding to Snowflake connection");
      progress.skip("Refreshing");
      return { bound: false, refreshed: false };
    }
    await progress.run("Binding to Snowflake connection", () => fabric.bind(workspaceId, modelId, connection));
    if (!input.refresh || importedTables(plan, input.mode).length === 0) {
      progress.skip("Refreshing");
      return { bound: true, refreshed: false };
    }
    await progress.run("Refreshing", () => fabric.refresh(workspaceId, modelId, name));
    return { bound: true, refreshed: true };
  })();

  const reporting = (async () => {
    if (!input.publishReport || Object.keys(plan.report ?? {}).length === 0) {
      progress.skip("Publishing report");
      return null;
    }
    return progress.run("Publishing report", async () => {
      const parts = repointReport(plan.report, modelId);
      const found = await fabric.items(workspaceId, "reports", name);
      if (found) {
        await fabric.updateDefinition(workspaceId, String(found.id), name, parts, "reports");
        return String(found.id);
      }
      await fabric.create(workspaceId, name, parts, "reports");
      const made = await fabric.items(workspaceId, "reports", name);
      return made ? String(made.id) : null;
    });
  })();

  const [saved, bound, report] = await Promise.allSettled([saving, binding, reporting]);
  for (const outcome of [saved, bound, report]) if (outcome.status === "rejected") throw outcome.reason;
  const { bound: isBound, refreshed } = (bound as PromiseFulfilledResult<{ bound: boolean; refreshed: boolean }>).value;
  const reportId = (report as PromiseFulfilledResult<string | null>).value;
  return { modelId, reportId, created: !existingId, bound: isBound, refreshed, warnings };
}
