// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";
import type { SnowflakeClient } from "./snowflake";

export const JOB_ID = /^[A-Za-z0-9_]{1,64}$/;

export interface SyncItem {
  group: "review" | "held";
  kind: string;
  key: [string, string, string];
  base: string | null;
  sv: string | null;
  pbi: string | null;
  detail: string;
}

export interface SyncResult {
  run_id: string;
  status: string;
  code: string | null;
  detail: string;
  to_pbi: number;
  to_sv: number;
  review: number;
  held: number;
  skipped: string[];
  items: SyncItem[];
}

export interface SyncJob {
  jobId: string;
  viewFqn: string;
  workspaceId: string;
  modelId: string;
  isWriter: boolean;
  schedule: string;
  warehouse: string;
  status: string;
  statusDetail: string;
  failures: number;
  policy: Record<string, unknown>;
  lastRun: { status: string; mode: string; startedAt: string } | null;
  openReview: number;
}

export interface ReviewItem {
  itemId: number;
  jobId: string;
  kind: string;
  fieldKind: string;
  fieldIdentity: string;
  fieldAttr: string;
  base: string | null;
  sv: string | null;
  pbi: string | null;
  proposed: string | null;
  reason: string;
  state: string;
  createdAt: string;
}

export interface AuditRow {
  event: string;
  runId: string | null;
  actor: string;
  actorRole: string;
  at: string;
  detail: unknown;
}

export interface RunRow {
  runId: string;
  mode: string;
  status: string;
  triggeredBy: string;
  startedAt: string;
}

export interface JobSpec {
  job_id: string;
  view_fqn: string;
  workspace_id: string;
  model_id: string;
  is_writer: boolean;
  policy: Record<string, unknown>;
  schedule: string;
  warehouse: string;
}

type Row = Record<string, unknown>;

function str(value: unknown): string {
  return value === null || value === undefined ? "" : String(value);
}

function nullable(value: unknown): string | null {
  return value === null || value === undefined ? null : String(value);
}

function variant(value: unknown): unknown {
  if (typeof value !== "string") return value ?? null;
  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

/** A procedure returns one OBJECT cell; the connector may hand it back as text. */
export function unwrap<T>(rows: Row[]): T {
  const first = rows[0];
  const value = first ? Object.values(first)[0] : null;
  return variant(value) as T;
}

const ROLE_REFUSAL = /PermissionError: this needs the ([A-Z0-9_]+) role/;

/** Calls a sync procedure; its role check comes back as a Python traceback, so name the missing role instead. */
async function call(client: SnowflakeClient, sql: string, binds: unknown[]): Promise<Row[]> {
  try {
    return await client.query(sql, binds);
  } catch (error) {
    const role = error instanceof Error ? ROLE_REFUSAL.exec(error.message)?.[1] : undefined;
    const writers = error instanceof Error ? /PBIGEN152: ([^\n]*)/.exec(error.message)?.[1] : undefined;
    if (writers) throw new AppError(409, "SYNC_MULTIPLE_WRITERS", writers.replace(/\s*\(?(?:Traceback|File ")[\s\S]*$/, "").trim());
    if (role) throw new AppError(403, "SYNC_ROLE", "This needs the " + role + " role. Ask an administrator to grant it to you.");
    throw error;
  }
}

export async function planJob(client: SnowflakeClient, schema: string, jobId: string): Promise<SyncResult> {
  return unwrap<SyncResult>(await call(client, "CALL " + schema + ".PLAN_SYNC_JOB(?)", [jobId]));
}

export async function runJob(client: SnowflakeClient, schema: string, jobId: string, mode: "RUN" | "ADOPT"): Promise<SyncResult> {
  return unwrap<SyncResult>(await call(client, "CALL " + schema + ".RUN_SYNC_JOB(?, ?)", [jobId, mode]));
}

export async function saveJob(client: SnowflakeClient, schema: string, job: JobSpec): Promise<{ job_id: string; task: string }> {
  return unwrap(await call(client, "CALL " + schema + ".SAVE_SYNC_JOB(PARSE_JSON(?))", [JSON.stringify(job)]));
}

export async function setState(client: SnowflakeClient, schema: string, action: string, jobId: string): Promise<Record<string, unknown>> {
  return unwrap(await call(client, "CALL " + schema + ".SET_SYNC_STATE(?, ?)", [action, jobId]));
}

export async function rollback(client: SnowflakeClient, schema: string, jobId: string, version: number): Promise<{ job_id: string; base_version: number }> {
  return unwrap(await call(client, "CALL " + schema + ".ROLLBACK_SYNC_JOB(?, ?)", [jobId, version]));
}

export async function decide(client: SnowflakeClient, schema: string, ids: number[], decision: string, reason: string, take: "sv" | "pbi" | null = null): Promise<{ decided: number }> {
  return unwrap(await call(client, "CALL " + schema + ".APPLY_SV_REVIEW(PARSE_JSON(?), ?, ?, ?)", [JSON.stringify(ids), decision, reason, take]));
}

export async function migrate(client: SnowflakeClient, schema: string, views: Record<string, string>): Promise<{ migrated: string[]; skipped: Record<string, string> }> {
  return unwrap(await call(client, "CALL " + schema + ".MIGRATE_PUBLISH_RECORDS(PARSE_JSON(?))", [JSON.stringify(views)]));
}

const JOB_COLUMNS =
  "j.JOB_ID, j.VIEW_FQN, j.WORKSPACE_ID, j.MODEL_ID, j.IS_WRITER, j.SCHEDULE, j.WAREHOUSE, j.STATUS, j.STATUS_DETAIL, " +
  "j.CONSECUTIVE_FAILURES, TO_JSON(j.POLICY) AS POLICY, ";

function jobsSql(schema: string, jobId: string | undefined, denormalised: boolean): string {
  const where = jobId ? " WHERE JOB_ID = ?" : "";
  const openReview =
    "OPEN_REVIEW AS (SELECT JOB_ID, COUNT(*) AS N FROM " + schema + ".PBIPGEN_SYNC_REVIEW WHERE STATE = 'OPEN'" +
    (jobId ? " AND JOB_ID = ?" : "") + " GROUP BY JOB_ID)";
  const from = " FROM " + schema + ".PBIPGEN_SYNC_JOBS j";
  const tail = " LEFT JOIN OPEN_REVIEW o ON o.JOB_ID = j.JOB_ID" + (jobId ? " WHERE j.JOB_ID = ?" : "") + " ORDER BY j.JOB_ID";
  if (denormalised) {
    return "WITH " + openReview + " SELECT " + JOB_COLUMNS +
      "j.LAST_RUN_STATUS, j.LAST_RUN_MODE, TO_VARCHAR(j.LAST_RUN_AT) AS LAST_RUN_AT, COALESCE(o.N, 0) AS OPEN_REVIEW" + from + tail;
  }
  // Schemas installed before the LAST_RUN_* columns: find the latest run the slow way.
  return "WITH LAST_RUN AS (SELECT JOB_ID, STATUS, MODE, TO_VARCHAR(STARTED_AT) AS STARTED_AT FROM " + schema + ".PBIPGEN_SYNC_RUNS" + where +
    " QUALIFY ROW_NUMBER() OVER (PARTITION BY JOB_ID ORDER BY STARTED_AT DESC) = 1), " + openReview + " SELECT " + JOB_COLUMNS +
    "r.STATUS AS LAST_RUN_STATUS, r.MODE AS LAST_RUN_MODE, r.STARTED_AT AS LAST_RUN_AT, COALESCE(o.N, 0) AS OPEN_REVIEW" + from +
    " LEFT JOIN LAST_RUN r ON r.JOB_ID = j.JOB_ID" + tail;
}

const message = (error: unknown) => (error instanceof Error ? error.message : String(error));

/** Every job, or just `jobId`, with its latest run and open review count. */
export async function listJobs(client: SnowflakeClient, schema: string, jobId?: string): Promise<{ jobs: SyncJob[]; globalPaused: boolean; installed: boolean }> {
  const binds = (legacy: boolean) => (jobId ? (legacy ? [jobId, jobId, jobId] : [jobId, jobId]) : []);
  // Both statements go out at once; the settings result is only read once the jobs query has succeeded.
  const main = client.query(jobsSql(schema, jobId, true), binds(false));
  const settings = client.query("SELECT GLOBAL_PAUSED FROM " + schema + ".PBIPGEN_SYNC_SETTINGS LIMIT 1", []);
  settings.catch(() => undefined);
  let rows: Row[];
  try {
    rows = await main.catch((error: unknown) => {
      if (!/invalid identifier .*LAST_RUN_/i.test(message(error))) throw error;
      return client.query(jobsSql(schema, jobId, false), binds(true));
    });
  } catch (error) {
    if (/does not exist or not authorized/i.test(message(error))) {
      return { jobs: [], globalPaused: false, installed: false };
    }
    throw error;
  }
  const settingsRows = await settings;
  const jobs = rows.map((r: Row) => ({
    jobId: str(r.JOB_ID),
    viewFqn: str(r.VIEW_FQN),
    workspaceId: str(r.WORKSPACE_ID),
    modelId: str(r.MODEL_ID),
    isWriter: Boolean(r.IS_WRITER),
    schedule: str(r.SCHEDULE),
    warehouse: str(r.WAREHOUSE),
    status: str(r.STATUS),
    statusDetail: str(r.STATUS_DETAIL),
    failures: Number(r.CONSECUTIVE_FAILURES ?? 0),
    policy: (variant(r.POLICY) as Record<string, unknown> | null) ?? {},
    lastRun: r.LAST_RUN_STATUS ? { status: str(r.LAST_RUN_STATUS), mode: str(r.LAST_RUN_MODE), startedAt: str(r.LAST_RUN_AT) } : null,
    openReview: Number(r.OPEN_REVIEW ?? 0),
  }));
  return { jobs, globalPaused: Boolean(settingsRows[0]?.GLOBAL_PAUSED), installed: true };
}

export async function listReview(client: SnowflakeClient, schema: string, jobId: string | null): Promise<ReviewItem[]> {
  const where = jobId ? " WHERE JOB_ID = ?" : " WHERE STATE = 'OPEN'";
  const rows = await client.query(
    "SELECT ITEM_ID, JOB_ID, KIND, FIELD_KIND, FIELD_IDENTITY, FIELD_ATTR, BASE_VALUE, SV_VALUE, PBI_VALUE, " +
      "PROPOSED, REASON, STATE, TO_VARCHAR(CREATED_AT) AS CREATED_AT FROM " + schema + ".PBIPGEN_SYNC_REVIEW" + where +
      " ORDER BY ITEM_ID DESC LIMIT 200",
    jobId ? [jobId] : [],
  );
  return rows.map((r: Row) => ({
    itemId: Number(r.ITEM_ID),
    jobId: str(r.JOB_ID),
    kind: str(r.KIND),
    fieldKind: str(r.FIELD_KIND),
    fieldIdentity: str(r.FIELD_IDENTITY),
    fieldAttr: str(r.FIELD_ATTR),
    base: nullable(r.BASE_VALUE),
    sv: nullable(r.SV_VALUE),
    pbi: nullable(r.PBI_VALUE),
    proposed: nullable(r.PROPOSED),
    reason: str(r.REASON),
    state: str(r.STATE),
    createdAt: str(r.CREATED_AT),
  }));
}

export async function listHistory(client: SnowflakeClient, schema: string, jobId: string): Promise<{ runs: RunRow[]; audit: AuditRow[]; baseVersions: number[] }> {
  const [runs, audit, versions] = await Promise.all([
    client.query(
      "SELECT RUN_ID, MODE, STATUS, TRIGGERED_BY, TO_VARCHAR(STARTED_AT) AS STARTED_AT FROM " + schema +
        ".PBIPGEN_SYNC_RUNS WHERE JOB_ID = ? ORDER BY STARTED_AT DESC LIMIT 50",
      [jobId],
    ),
    client.query(
      "SELECT EVENT, RUN_ID, ACTOR, ACTOR_ROLE, TO_VARCHAR(AT) AS AT, TO_JSON(DETAIL) AS DETAIL FROM " + schema +
        ".PBIPGEN_SYNC_AUDIT WHERE JOB_ID = ? ORDER BY AUDIT_ID DESC LIMIT 100",
      [jobId],
    ),
    client.query(
      "SELECT VERSION FROM " + schema + ".PBIPGEN_SYNC_SNAPSHOTS WHERE JOB_ID = ? AND SIDE = 'BASE' ORDER BY VERSION DESC LIMIT 20",
      [jobId],
    ),
  ]);
  return {
    runs: runs.map((r: Row) => ({ runId: str(r.RUN_ID), mode: str(r.MODE), status: str(r.STATUS), triggeredBy: str(r.TRIGGERED_BY), startedAt: str(r.STARTED_AT) })),
    audit: audit.map((r: Row) => ({ event: str(r.EVENT), runId: nullable(r.RUN_ID), actor: str(r.ACTOR), actorRole: str(r.ACTOR_ROLE), at: str(r.AT), detail: variant(r.DETAIL) })),
    baseVersions: versions.map((r: Row) => Number(r.VERSION)),
  };
}
