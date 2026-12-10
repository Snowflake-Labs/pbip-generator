// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { cronProblems } from "./schedule";
import type { SyncJob } from "./sync";

export const JOB_ID = /^[A-Za-z0-9_]{1,64}$/;
const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
const GUID_IN = "([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})";

export const isGuid = (text: string) => GUID.test(text.trim());

/** The last part of a view FQN, unquoted: `DB.SCH."My view"` gives `My view`. */
function viewName(fqn: string): string {
  const quoted = /"((?:[^"]|"")+)"\s*$/.exec(fqn);
  if (quoted) return quoted[1]!.replace(/""/g, '"');
  return fqn.split(".").pop() ?? "";
}

/** `<VIEW>_SYNC`, upper snake case, with the lowest free `_N` when that id is taken. Always fits JOB_ID. */
export function suggestJobId(viewFqn: string, taken: Iterable<string>): string {
  const used = new Set([...taken].map((t) => t.toUpperCase()));
  const base = viewName(viewFqn).toUpperCase().replace(/[^A-Z0-9]+/g, "_").replace(/^_+|_+$/g, "") || "VIEW";
  for (let n = 1; ; n++) {
    const suffix = "_SYNC" + (n > 1 ? "_" + n : "");
    const id = base.slice(0, 64 - suffix.length).replace(/_+$/, "") + suffix;
    if (!used.has(id)) return id;
  }
}

/** Workspace and semantic model ids pulled from a Power BI or Fabric URL (or a bare GUID, taken as the model). */
export function parseFabricUrl(text: string): { workspaceId?: string; modelId?: string } {
  const t = text.trim();
  if (isGuid(t)) return {};
  const ws = new RegExp("/(?:groups|workspaces)/" + GUID_IN, "i").exec(t);
  const model = new RegExp("/(?:datasets|semanticmodels)/" + GUID_IN, "i").exec(t);
  const out: { workspaceId?: string; modelId?: string } = {};
  if (ws) out.workspaceId = ws[1]!.toLowerCase();
  if (model) out.modelId = model[1]!.toLowerCase();
  return out;
}

export interface JobForm {
  jobId: string;
  viewFqn: string;
  workspaceId: string;
  modelId: string;
  schedule: string;
  warehouse: string;
  isWriter: boolean;
}

export interface Validation {
  errors: Partial<Record<keyof JobForm, string>>;
  warnings: Partial<Record<keyof JobForm, string>>;
}

/** Per-field problems with a job before it is saved; the server checks again, and is the authority. */
export function validateJob(form: JobForm, jobs: SyncJob[], editingId?: string): Validation {
  const errors: Validation["errors"] = {};
  const warnings: Validation["warnings"] = {};
  const id = form.jobId.trim();
  if (!id) errors.jobId = "Give the job an id.";
  else if (!JOB_ID.test(id)) errors.jobId = "Use letters, digits and underscores only, up to 64.";
  else if (!editingId && jobs.some((j) => j.jobId.toUpperCase() === id.toUpperCase())) errors.jobId = "A job called " + id + " already exists.";
  if (!form.viewFqn.trim()) errors.viewFqn = "Choose a semantic view.";
  else if (form.viewFqn.split(".").length < 3) errors.viewFqn = "Use the fully qualified name, DB.SCHEMA.VIEW.";
  if (!form.workspaceId.trim()) errors.workspaceId = "Choose a workspace.";
  else if (!isGuid(form.workspaceId)) errors.workspaceId = "A workspace id is a GUID, like 1f2e3d4c-....";
  if (!form.modelId.trim()) errors.modelId = "Choose a semantic model.";
  else if (!isGuid(form.modelId)) errors.modelId = "A semantic model id is a GUID, like 1f2e3d4c-....";
  const schedule = cronProblems(form.schedule);
  if (schedule.length) errors.schedule = schedule[0]!.charAt(0).toUpperCase() + schedule[0]!.slice(1) + ".";
  if (!form.warehouse.trim()) errors.warehouse = "Choose a warehouse for the task.";
  if (form.isWriter) {
    const other = jobs.find((j) => j.isWriter && j.viewFqn.toUpperCase() === form.viewFqn.trim().toUpperCase() && j.jobId !== editingId);
    if (other) warnings.isWriter = "Job " + other.jobId + " is already the writer for this view; saving will be refused while it is.";
  }
  return { errors, warnings };
}

export type Owner = "SNOWFLAKE" | "POWERBI" | "REVIEW";

/** The policy fields the form edits, with the defaults from `Policy` in pbipgen/sync/policy.py. */
export const POLICY_DEFAULTS = {
  auto_apply_pbi: true,
  auto_apply_sv: false,
  non_writer_drift: "revert" as "revert" | "keep" | "hold",
  refresh_after_write: false,
  max_measures_per_run: 25,
  rel_tol: 1e-6,
  owners: {
    expression: "SNOWFLAKE",
    format_string: "POWERBI",
    display_folder: "POWERBI",
    hidden: "POWERBI",
    description: "REVIEW",
    name: "REVIEW",
    exists: "REVIEW",
  } as Record<string, Owner>,
};

export type PolicyForm = typeof POLICY_DEFAULTS;

/** A saved policy override laid over the defaults, for editing. Keys the form doesn't edit are kept by `policyOverrides`. */
export function policyForm(saved: Record<string, unknown>): PolicyForm {
  const owners = { ...POLICY_DEFAULTS.owners };
  for (const [attr, who] of Object.entries((saved.owners ?? {}) as Record<string, unknown>)) {
    if (attr in owners) owners[attr] = String(who).toUpperCase() as Owner;
  }
  const pick = <K extends Exclude<keyof PolicyForm, "owners">>(k: K): PolicyForm[K] =>
    (typeof saved[k] === typeof POLICY_DEFAULTS[k] ? saved[k] : POLICY_DEFAULTS[k]) as PolicyForm[K];
  return {
    auto_apply_pbi: pick("auto_apply_pbi"),
    auto_apply_sv: pick("auto_apply_sv"),
    non_writer_drift: pick("non_writer_drift"),
    refresh_after_write: pick("refresh_after_write"),
    max_measures_per_run: pick("max_measures_per_run"),
    rel_tol: pick("rel_tol"),
    owners,
  };
}

/**
 * The sparse override to save: only what differs from the defaults, plus any saved keys the form doesn't edit
 * (`reverse_translator`, say), so editing a job never drops them. `is_writer` is a column of its own, never a policy key.
 */
export function policyOverrides(form: PolicyForm, saved: Record<string, unknown> = {}): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(saved)) if (!(k in POLICY_DEFAULTS) && k !== "is_writer") out[k] = v;
  for (const k of Object.keys(POLICY_DEFAULTS) as (keyof PolicyForm)[]) {
    if (k === "owners") continue;
    if (form[k] !== POLICY_DEFAULTS[k]) out[k] = form[k];
  }
  const owners = Object.fromEntries(Object.entries(form.owners).filter(([a, w]) => POLICY_DEFAULTS.owners[a] !== w));
  if (Object.keys(owners).length) out.owners = owners;
  return out;
}

/** Problems with the policy fields, keyed like `PolicyForm`. */
export function policyProblems(form: PolicyForm): Partial<Record<keyof PolicyForm, string>> {
  const out: Partial<Record<keyof PolicyForm, string>> = {};
  if (!Number.isInteger(form.max_measures_per_run) || form.max_measures_per_run < 1) out.max_measures_per_run = "Use a whole number of at least 1.";
  if (!Number.isFinite(form.rel_tol) || form.rel_tol < 0) out.rel_tol = "Use a number of 0 or more.";
  return out;
}
