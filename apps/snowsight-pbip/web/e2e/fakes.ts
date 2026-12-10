// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { installE2eHook } from "../lib/e2e";
import type { HttpResponse, Transport } from "../lib/fabric/client";
import { AppError } from "../lib/errors";
import type { SnowflakeClient } from "../lib/snowflake";

const b64 = (s: string) => Buffer.from(s).toString("base64");
const json = (status: number, body: unknown): HttpResponse => ({ status, headers: {}, text: JSON.stringify(body) });

/** Fabric ids are GUIDs; the sync form checks them. */
export const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
export const SALES_MODEL_ID = "22222222-2222-4222-8222-222222222222";
/** Every body sent to SAVE_SYNC_JOB, newest last, for the e2e tests to inspect. */
export const savedJobs: unknown[] = [];

const records = new Map<string, { manifest: unknown; version: number; by: string }>();
const items = { model: false, report: false };

const PLAN = {
  name: "TPCH",
  report: { "definition.pbir": b64('{"datasetReference":{"byConnection":{"pbiModelDatabaseName":"__MODEL_ID__"}}}') },
  created: true,
  aborted: false,
  parts: { "definition/model.tmdl": b64("model TPCH") },
  manifest: { objects: {} },
  diagnostics: [{ code: "PBIGEN001", severity: "WARNING", subject: "ORDERS", message: "Example warning.", detail: "", remedy: "None." }],
  partitions: [{ server: "account.snowflakecomputing.com", warehouse: "WH" }],
  table_modes: { ORDERS: "directQuery", CUSTOMER: "directQuery" },
};

const snowflake: SnowflakeClient = {
  async query(sql, binds = []) {
    if (sql.startsWith("SHOW SEMANTIC VIEWS")) return [
      { name: "TPCH_SV", database_name: "DATABASE", schema_name: "SCHEMA" },
      { name: "SALES_SV", database_name: "DATABASE", schema_name: "SCHEMA" },
      { name: "REVENUE_SV", database_name: "ANALYTICS", schema_name: "FINANCE" },
    ];
    if (sql.startsWith("SHOW WAREHOUSES")) return [{ name: "COMPUTE_WH", size: "X-Small", state: "SUSPENDED" }, { name: "WH", size: "X-Small", state: "STARTED" }];
    if (sql.startsWith("SELECT CURRENT_WAREHOUSE")) return [{ W: "WH" }];
    if (sql.includes("SAVE_SYNC_JOB")) {
      const job = JSON.parse(String(binds[0])) as { job_id?: string };
      savedJobs.push(job);
      return [{ R: JSON.stringify({ job_id: job.job_id, task: "PBIPGEN_SYNC_" + job.job_id }) }];
    }
    if (sql.startsWith("SELECT CURRENT_ROLE")) return [{ R: "E2E_ROLE" }];
    if (sql.startsWith("SHOW PROCEDURES LIKE 'RUN_SYNC_JOB'")) return [{ name: "RUN_SYNC_JOB" }];
    if (sql.includes("COUNT_IF(STATUS <> 'ACTIVE')")) return [{ N: 1, INACTIVE: 0 }];
    if (sql.includes("PBIPGEN_SYNC_JOBS j")) {
      return [{ JOB_ID: "TPCH_SYNC", VIEW_FQN: "DATABASE.SCHEMA.TPCH_SV", WORKSPACE_ID: WORKSPACE_ID, MODEL_ID: SALES_MODEL_ID, IS_WRITER: true, SCHEDULE: "USING CRON 7 * * * * UTC", WAREHOUSE: "WH", STATUS: "ACTIVE", STATUS_DETAIL: "", CONSECUTIVE_FAILURES: 0, POLICY: "{}", LAST_RUN_STATUS: "OK", LAST_RUN_MODE: "RUN", LAST_RUN_AT: "2026-01-01 00:07:00", OPEN_REVIEW: 1 }];
    }
    if (sql.includes("PBIPGEN_SYNC_SETTINGS")) return [{ GLOBAL_PAUSED: false }];
    if (sql.includes("PBIPGEN_SYNC_REVIEW")) {
      return [{ ITEM_ID: 7, JOB_ID: "TPCH_SYNC", KIND: "CONFLICT", FIELD_KIND: "measure", FIELD_IDENTITY: "REVENUE", FIELD_ATTR: "description", BASE_VALUE: "Revenue", SV_VALUE: "Net revenue", PBI_VALUE: "Gross revenue", PROPOSED: null, REASON: "both sides changed", STATE: "OPEN", CREATED_AT: "2026-01-01 00:00:00" }];
    }
    if (sql.includes("PBIPGEN_SYNC_RUNS") || sql.includes("PBIPGEN_SYNC_AUDIT") || sql.includes("PBIPGEN_SYNC_SNAPSHOTS")) return [];
    if (sql.includes("PLAN_SYNC_JOB") || sql.includes("RUN_SYNC_JOB(")) {
      return [{ R: JSON.stringify({ run_id: "r1", status: "PLANNED", code: null, detail: "", to_pbi: 1, to_sv: 0, review: 1, held: 0, skipped: [], items: [{ group: "review", kind: "CONFLICT", key: ["measure", "REVENUE", "description"], base: "Revenue", sv: "Net revenue", pbi: "Gross revenue", detail: "both sides changed" }] }) }];
    }
    if (sql.includes("APPLY_SV_REVIEW")) return [{ R: JSON.stringify({ decided: 1 }) }];
    if (sql.startsWith("SHOW PROCEDURES")) {
      return ["PREVIEW_PBIP_FROM_SEMANTIC_VIEW", "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW", "PLAN_FABRIC_PUBLISH", "REHASH_FABRIC_RECORD"].map((name) => ({ name }));
    }
    if (sql.includes("PBIPGEN_PUBLISH_RECORDS LIMIT 1")) return [{ 1: 1 }];
    if (sql.includes("PREVIEW_PBIP_FROM_SEMANTIC_VIEW")) {
      const cfg = JSON.parse(String(binds.find((b) => typeof b === "string" && b.startsWith("{")) ?? "{}")) as {
        storage?: { tables?: Record<string, string>; allow_limited_relationships?: boolean };
      };
      const override = cfg.storage?.tables ?? {};
      const mode = (n: string) => override[n] ?? "directQuery";
      const mixed = mode("ORDERS") !== mode("CUSTOMER") && [mode("ORDERS"), mode("CUSTOMER")].every((m) => m !== "dual");
      if (mixed && !cfg.storage?.allow_limited_relationships) {
        throw new AppError(502, "SNOWFLAKE", [
          "Python Interpreter Error: Traceback (most recent call last):",
          "ValueError: the overlay does not fit the model:",
          "  [PBIGEN085] ERROR ORDERS._PBI_KEY_O_CUSTKEY -> CUSTOMER._PBI_KEY_C_CUSTKEY: the modes differ, so this is a limited relationship",
        ].join("\n"));
      }
      const diagnostics = mixed
        ? [...PLAN.diagnostics, { code: "PBIGEN085", severity: "WARNING", subject: "ORDERS", message: "Import and DirectQuery tables are related.", detail: "", remedy: "Use Dual." }]
        : PLAN.diagnostics;
      const col = (name: string, key = false) => ({ name, type: "text", role: "dimension", hidden: false, key });
      return [{ R: JSON.stringify({
        name: "TPCH", files: { "TPCH.pbip": 120 }, diagnostics, partitions: PLAN.partitions,
        tables: [
          { name: "ORDERS", mode: mode("ORDERS"), columns: [col("O_ORDERKEY", true), col("O_CUSTKEY")], measures: ["Total Price"] },
          { name: "CUSTOMER", mode: mode("CUSTOMER"), columns: [col("C_CUSTKEY", true), col("C_NAME")], measures: [] },
        ],
        relationships: [{ from_table: "ORDERS", from_column: "O_CUSTKEY", to_table: "CUSTOMER", to_column: "C_CUSTKEY", active: true, cross_filter: "oneDirection", to_cardinality: "one" }],
      }) }];
    }
    if (sql.includes("EXPORT_PBIP_ZIP_URL")) return [{ R: "https://example.invalid/tpch.zip" }];
    if (sql.startsWith("SELECT MANIFEST")) {
      const rec = records.get(String(binds[0]) + "/" + String(binds[1]));
      return rec ? [{ MANIFEST: JSON.stringify(rec.manifest), VERSION: rec.version }] : [];
    }
    if (sql.includes("PLAN_FABRIC_PUBLISH")) return [{ R: JSON.stringify({ ...PLAN, name: String(binds[4]), created: !items.model }) }];
    if (sql.includes("REHASH_FABRIC_RECORD")) return [{ R: JSON.stringify({ objects: { rehashed: true } }) }];
    if (sql.startsWith("INSERT INTO")) {
      const key = String(binds[0]) + "/" + String(binds[1]);
      if (records.has(key)) return [{ "number of rows inserted": 0 }];
      records.set(key, { manifest: JSON.parse(String(binds[3])), version: 1, by: "E2E_USER" });
      return [{ "number of rows inserted": 1 }];
    }
    if (sql.startsWith("UPDATE")) {
      const key = String(binds[1]) + "/" + String(binds[2]);
      const rec = records.get(key);
      if (!rec || rec.version !== Number(binds[4])) return [{ "number of rows updated": 0 }];
      records.set(key, { manifest: JSON.parse(String(binds[0])), version: rec.version + 1, by: rec.by });
      return [{ "number of rows updated": 1 }];
    }
    if (sql.includes("PBIPGEN_PUBLISH_RECORDS WHERE")) {
      return [...records.entries()].map(([key, r]) => ({
        WORKSPACE: key.split("/")[0], ITEM_NAME: key.split("/")[1], ITEM_TYPE: "SemanticModel",
        VERSION: r.version, PUBLISHED_AT: "2026-01-01T00:00:00Z", PUBLISHED_BY: r.by,
      }));
    }
    return [];
  },
};

const transport: Transport = async (method, url) => {
  if (url.endsWith("/workspaces")) return json(200, { value: [{ id: WORKSPACE_ID, displayName: "Sales", capacityId: "c1" }] });
  if (url.endsWith("/semanticModels") && method === "GET") return json(200, { value: [{ id: SALES_MODEL_ID, displayName: "Sales model" }, ...(items.model ? [{ id: "m1", displayName: "TPCH_SV" }] : [])] });
  if (url.endsWith("/semanticModels") && method === "POST") {
    items.model = true;
    // Accepted as Fabric does: the regional Location must not be followed, the operation id must be.
    return {
      status: 202,
      headers: { "x-ms-operation-id": "e2e-op-model-1", location: "https://wabi-e2e-redirect.analysis.windows.net/v1/operations/x", "retry-after": "1" },
      text: "",
    };
  }
  if (url.endsWith("/operations/e2e-op-model-1")) return json(200, { status: "Succeeded" });
  if (url.endsWith("/operations/e2e-op-model-1/result")) return json(200, { id: "m1" });
  if (url.endsWith("/reports") && method === "GET") return json(200, { value: items.report ? [{ id: "r1", displayName: "TPCH_SV" }] : [] });
  if (url.endsWith("/reports") && method === "POST") {
    items.report = true;
    return json(200, {});
  }
  if (url.includes("getDefinition")) return json(200, { definition: { parts: [{ path: "definition/model.tmdl", payload: b64("model TPCH") }] } });
  if (url.endsWith("/connections")) {
    return json(200, { value: [{ id: "cn1", displayName: "Snowflake WH", connectivityType: "ShareableCloud", connectionDetails: { type: "Snowflake", path: "account.snowflakecomputing.com;WH" } }] });
  }
  return json(200, { value: [] });
};

/** Answers the health checks' egress probes and service-principal token requests. */
const fetcher = async (url: string): Promise<Response> =>
  url.endsWith("/oauth2/v2.0/token") ? Response.json({ access_token: "e2e-token", expires_in: 3600 }) : new Response(null, { status: 200 });

export function installFakes(): void {
  installE2eHook({ snowflake, transport, fetcher });
}
