// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { loadConfig } from "./config";
import { AppError, toResponse } from "./errors";
import { checkCsrf } from "./session";
import { clientFor } from "./snowflake";
import { JOB_ID, decide, listHistory, listJobs, listReview, migrate, planJob, rollback, runJob, saveJob, setState } from "./sync";
import { parseViewFqn } from "./validate";

async function readBody(request: Request): Promise<Record<string, unknown>> {
  try {
    const parsed: unknown = await request.json();
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function text(value: unknown, field: string, required = true, max = 256): string {
  if (value === undefined && !required) return "";
  if (typeof value !== "string" || value.length > max || (required && !value.trim())) {
    throw new AppError(400, "BAD_REQUEST", field + " is required.");
  }
  return value.trim();
}

function jobId(value: unknown): string {
  const id = text(value, "jobId");
  if (!JOB_ID.test(id)) throw new AppError(400, "BAD_REQUEST", "jobId may only contain letters, digits and underscores.");
  return id;
}

function json(body: unknown): Response {
  return Response.json(body);
}

export async function handleSyncJobs(request: Request): Promise<Response> {
  try {
    const id = new URL(request.url).searchParams.get("jobId");
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await listJobs(client, config.schema, id ? jobId(id) : undefined));
  } catch (error) {
    return toResponse(error);
  }
}

/** Everything the job page shows, in one request: the job (null when absent), its review queue and its history. */
export async function handleSyncJob(request: Request): Promise<Response> {
  try {
    const id = jobId(new URL(request.url).searchParams.get("jobId") ?? "");
    const config = loadConfig();
    const client = await clientFor(request, config);
    // All three go out together. The review and history failures only matter once the job is known to
    // exist: without the sync tables or the job, the page shows "not found" rather than an error.
    const caught = <T,>(p: Promise<T>) => p.then((value) => ({ value }), (error: unknown) => ({ error }));
    const [jobs, items, history] = await Promise.all([
      listJobs(client, config.schema, id),
      caught(listReview(client, config.schema, id)),
      caught(listHistory(client, config.schema, id)),
    ]);
    const job = jobs.jobs[0] ?? null;
    const base = { job, globalPaused: jobs.globalPaused, installed: jobs.installed };
    if (!job) return json({ ...base, review: [], history: { runs: [], audit: [], baseVersions: [] } });
    if ("error" in items) throw items.error;
    if ("error" in history) throw history.error;
    return json({ ...base, review: items.value, history: history.value });
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncSave(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const policy = body.policy ?? {};
    if (typeof policy !== "object" || policy === null || Array.isArray(policy)) {
      throw new AppError(400, "BAD_REQUEST", "policy must be an object.");
    }
    const config = loadConfig();
    const client = await clientFor(request, config);
    const result = await saveJob(client, config.schema, {
      job_id: jobId(body.jobId),
      view_fqn: parseViewFqn(body.viewFqn),
      workspace_id: text(body.workspaceId, "workspaceId"),
      model_id: text(body.modelId, "modelId"),
      is_writer: body.isWriter === true,
      policy: policy as Record<string, unknown>,
      schedule: text(body.schedule, "schedule"),
      warehouse: text(body.warehouse, "warehouse"),
    });
    return json(result);
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncPlan(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await planJob(client, config.schema, jobId(body.jobId)));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncRun(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const mode = body.mode === "ADOPT" ? "ADOPT" : "RUN";
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await runJob(client, config.schema, jobId(body.jobId), mode));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncState(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const action = text(body.action, "action").toUpperCase();
    if (!["PAUSE", "RESUME", "UNLOCK", "PAUSE_ALL", "RESUME_ALL"].includes(action)) {
      throw new AppError(400, "BAD_REQUEST", "action must be PAUSE, RESUME, UNLOCK, PAUSE_ALL or RESUME_ALL.");
    }
    const id = action.endsWith("_ALL") ? "" : jobId(body.jobId);
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await setState(client, config.schema, action, id));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncRollback(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const version = Number(body.version);
    if (!Number.isInteger(version) || version < 1) throw new AppError(400, "BAD_REQUEST", "version must be a positive integer.");
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await rollback(client, config.schema, jobId(body.jobId), version));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncReview(request: Request): Promise<Response> {
  try {
    const url = new URL(request.url);
    const id = url.searchParams.get("jobId");
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json({ items: await listReview(client, config.schema, id ? jobId(id) : null) });
  } catch (error) {
    return toResponse(error);
  }
}

const MAX_DECIDE_ITEMS = 100;

export async function handleSyncDecide(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const ids = body.itemIds;
    if (!Array.isArray(ids) || ids.length === 0 || ids.length > MAX_DECIDE_ITEMS || !ids.every((i) => Number.isInteger(i))) {
      throw new AppError(400, "BAD_REQUEST", "itemIds must be a list of at most " + MAX_DECIDE_ITEMS + " review item ids.");
    }
    const decision = text(body.decision, "decision").toUpperCase();
    if (decision !== "APPROVED" && decision !== "REJECTED") {
      throw new AppError(400, "BAD_REQUEST", "decision must be APPROVED or REJECTED.");
    }
    const take = body.take === undefined || body.take === null || body.take === "" ? null : body.take;
    if (take !== null && take !== "sv" && take !== "pbi") {
      throw new AppError(400, "BAD_REQUEST", "take must be sv or pbi.");
    }
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await decide(client, config.schema, ids as number[], decision, text(body.reason, "reason", false, 1000), take));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncHistory(request: Request): Promise<Response> {
  try {
    const id = jobId(new URL(request.url).searchParams.get("jobId") ?? "");
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await listHistory(client, config.schema, id));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleSyncMigrate(request: Request): Promise<Response> {
  try {
    checkCsrf(request);
    const body = await readBody(request);
    const raw = body.views;
    if (typeof raw !== "object" || raw === null || Array.isArray(raw)) {
      throw new AppError(400, "BAD_REQUEST", "views must map \"<workspace>/<item>\" to a view name.");
    }
    const views: Record<string, string> = {};
    for (const [key, value] of Object.entries(raw)) {
      if (key.length > 256) throw new AppError(400, "BAD_REQUEST", "a workspace/item key is too long.");
      views[key] = parseViewFqn(value);
    }
    const config = loadConfig();
    const client = await clientFor(request, config);
    return json(await migrate(client, config.schema, views));
  } catch (error) {
    return toResponse(error);
  }
}
