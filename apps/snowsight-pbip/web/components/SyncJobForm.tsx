// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { api } from "@/lib/api";
import { TTL, invalidate, useCached } from "@/lib/useCached";
import Combobox, { type ComboOption } from "./Combobox";
import SchedulePicker from "./SchedulePicker";
import InfoTip, { TipLabel } from "./InfoTip";
import type { TipKey } from "@/lib/helpText";
import { browserZone, staggerMinute, toCron } from "@/lib/schedule";
import {
  isGuid, parseFabricUrl, policyForm, policyOverrides, policyProblems, suggestJobId, validateJob,
  type JobForm, type Owner, type PolicyForm,
} from "@/lib/syncForm";
import type { SyncJob } from "@/lib/sync";

interface ViewRow { name: string; database: string; schema: string; fqn: string }
interface Named { id: string; name: string }
interface Warehouse { name: string; size: string; state: string }

/** A list loaded from the API, with its loading state and an error message when it failed. */
interface Loaded<T> { items: T[]; loading: boolean; error: string | null }

function loaded<T, K extends string>(r: { data?: Record<K, T[]>; loading: boolean; error: string | null }, field: K): Loaded<T> {
  return { items: r.data?.[field] ?? [], loading: r.loading, error: r.data ? null : r.error };
}

const ATTRS: [string, string][] = [
  ["exists", "Fields added or removed"], ["name", "Names"], ["expression", "Expressions"], ["description", "Descriptions"],
  ["format_string", "Format strings"], ["display_folder", "Display folders"], ["hidden", "Hidden flags"],
];
const OWNERS: [Owner, string][] = [["SNOWFLAKE", "Snowflake wins"], ["POWERBI", "Power BI wins"], ["REVIEW", "Ask a person"]];

const defaultSchedule = (seed: string) =>
  toCron({ spec: { kind: "hourly", minute: staggerMinute(seed), everyHours: 1 }, tz: browserZone() });

/** Adds the current value when the list doesn't have it, so a saved job always shows what it has. */
function withValue(options: ComboOption[], value: string, hint: string): ComboOption[] {
  if (!value || options.some((o) => o.value.toUpperCase() === value.toUpperCase())) return options;
  return [{ value, label: value, hint }, ...options];
}

interface Props {
  mode: "create" | "edit";
  /** The job being edited, or the fields to start a new one from (a view, or a job being duplicated). */
  initial?: Partial<SyncJob>;
  jobs: SyncJob[];
  onSaved: (jobId: string, preview: boolean) => void;
  onCancel?: () => void;
}

type Check = { tone: "ok" | "warn" | "err"; text: string };

/** Create or edit a sync job: pickers for each part, a schedule builder, policy settings, and checks before saving. */
export default function SyncJobForm({ mode, initial = {}, jobs, onSaved, onCancel }: Props) {
  const editing = mode === "edit";
  const [form, setForm] = useState<JobForm>(() => ({
    jobId: initial.jobId ?? "",
    viewFqn: initial.viewFqn ?? "",
    workspaceId: initial.workspaceId ?? "",
    modelId: initial.modelId ?? "",
    schedule: initial.schedule ?? "",
    warehouse: initial.warehouse ?? "",
    isWriter: initial.isWriter ?? false,
  }));
  const [idEdited, setIdEdited] = useState(editing);
  const [scheduleEdited, setScheduleEdited] = useState(!!initial.schedule);
  /** The picker remounts to follow the generated id's stagger until the schedule is edited, then stays put. */
  const [pickerKey, setPickerKey] = useState<string | null>(initial.schedule ? "saved" : null);
  const [policy, setPolicy] = useState<PolicyForm>(() => policyForm(initial.policy ?? {}));
  const [preview, setPreview] = useState(!editing);
  const [touched, setTouched] = useState<Set<keyof JobForm>>(new Set());
  const [attempted, setAttempted] = useState(false);
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [manual, setManual] = useState(false);
  const [pasted, setPasted] = useState("");

  const views = loaded<ViewRow, "views">(useCached<{ views: ViewRow[] }>("/api/views", TTL.list), "views");
  const workspaces = loaded<Named, "workspaces">(useCached<{ workspaces: Named[] }>("/api/fabric/workspaces", TTL.list), "workspaces");
  const whResult = useCached<{ warehouses: Warehouse[]; current: string }>("/api/warehouses", TTL.list);
  const warehouses = loaded<Warehouse, "warehouses">(whResult, "warehouses");
  const workspaceId = form.workspaceId;
  const modelsKey = !manual && isGuid(workspaceId) ? "/api/fabric/models?workspaceId=" + encodeURIComponent(workspaceId) : null;
  const models = loaded<Named, "models">(useCached<{ models: Named[] }>(modelsKey, TTL.list), "models");

  // Fabric unreachable: fall back to pasting ids.
  useEffect(() => {
    if (workspaces.error) setManual(true);
  }, [workspaces.error]);
  // Default the warehouse to the session's, once it is known.
  const currentWarehouse = whResult.data?.current;
  useEffect(() => {
    if (currentWarehouse) setForm((f) => (f.warehouse ? f : { ...f, warehouse: currentWarehouse }));
  }, [currentWarehouse]);

  const taken = useMemo(() => jobs.map((j) => j.jobId), [jobs]);
  const jobId = idEdited ? form.jobId : form.viewFqn ? suggestJobId(form.viewFqn, taken) : "";
  const schedule = scheduleEdited ? form.schedule : defaultSchedule(jobId);
  const current: JobForm = { ...form, jobId, schedule };

  const { errors, warnings } = validateJob(current, jobs, editing ? form.jobId : undefined);
  const policyErrors = policyProblems(policy);
  const blocked = Object.keys(errors).length > 0 || Object.keys(policyErrors).length > 0;
  const shown = (k: keyof JobForm) => (attempted || touched.has(k) ? errors[k] : undefined);

  const set = <K extends keyof JobForm>(k: K, v: JobForm[K]) => {
    setForm((f) => ({ ...f, [k]: v }));
    setTouched((t) => new Set(t).add(k));
    setChecks(null);
  };
  const setPol = <K extends keyof PolicyForm>(k: K, v: PolicyForm[K]) => setPolicy((p) => ({ ...p, [k]: v }));

  const viewOptions = withValue(
    views.items.map((v) => ({ value: v.fqn, label: v.fqn })),
    form.viewFqn, "not in your list",
  );
  const workspaceOptions = withValue(workspaces.items.map((w) => ({ value: w.id, label: w.name, hint: w.id })), form.workspaceId, "workspace id");
  const modelOptions = withValue(models.items.map((m) => ({ value: m.id, label: m.name, hint: m.id })), form.modelId, "model id");
  const warehouseOptions = withValue(
    warehouses.items.map((w) => ({ value: w.name, label: w.name, hint: [w.size, w.state].filter(Boolean).join(", ") })),
    form.warehouse, "not in your list",
  );
  const modelName = models.items.find((m) => m.id === form.modelId)?.name;

  const paste = (text: string) => {
    setPasted(text);
    const got = parseFabricUrl(text);
    if (got.workspaceId) set("workspaceId", got.workspaceId);
    if (got.modelId) set("modelId", got.modelId);
  };

  const runChecks = () => {
    setAttempted(true);
    const out: Check[] = [];
    const labels: [keyof JobForm, string][] = [
      ["jobId", "Job id"], ["viewFqn", "Semantic view"], ["workspaceId", "Workspace"], ["modelId", "Semantic model"],
      ["schedule", "Schedule"], ["warehouse", "Warehouse"],
    ];
    for (const [k, label] of labels) out.push(errors[k] ? { tone: "err", text: label + ": " + errors[k] } : { tone: "ok", text: label + " is set." });
    if (!errors.viewFqn && !views.error) {
      const found = views.items.some((v) => v.fqn.toUpperCase() === form.viewFqn.trim().toUpperCase());
      out.push(found ? { tone: "ok", text: "The view is one this role can see." } : { tone: "warn", text: "The view isn't in the list this role can see; the task may not be able to read it." });
    }
    if (!errors.modelId) {
      if (manual || models.error) out.push({ tone: "warn", text: "The model wasn't checked against the workspace, as Fabric isn't reachable from here." });
      else out.push(models.items.some((m) => m.id === form.modelId)
        ? { tone: "ok", text: "The model is in the workspace." }
        : { tone: "warn", text: "The model isn't in the workspace's list." });
    }
    if (warnings.isWriter) out.push({ tone: "warn", text: warnings.isWriter });
    for (const msg of Object.values(policyErrors)) out.push({ tone: "err", text: "Sync policy: " + msg });
    setChecks(out);
  };

  const save = (e: FormEvent) => {
    e.preventDefault();
    setAttempted(true);
    if (blocked) return;
    setSaving(true);
    setSaveError(null);
    const body = {
      jobId: jobId.trim(), viewFqn: form.viewFqn.trim(), workspaceId: form.workspaceId.trim(), modelId: form.modelId.trim(),
      schedule, warehouse: form.warehouse.trim(), isWriter: form.isWriter, policy: policyOverrides(policy, initial.policy ?? {}),
    };
    api("/api/sync/save", body)
      .then(() => {
        invalidate("/api/sync/job");
        onSaved(body.jobId, preview);
      })
      .catch((err: Error) => setSaveError(err.message))
      .finally(() => setSaving(false));
  };

  const err = (k: keyof JobForm, id: string) => shown(k) && <span className="field-error error" id={id}>{shown(k)}</span>;

  return (
    <form className="job-form" onSubmit={save} noValidate>
      <fieldset className="form-section">
        <legend><span className="step" aria-hidden="true">1</span>Source</legend>
        <div className="form-grid">
          <div className="field">
            <TipLabel htmlFor="sj-view" tip="sync.view">Semantic view</TipLabel>
            <Combobox
              id="sj-view" mono options={viewOptions} value={form.viewFqn} onChange={(v) => set("viewFqn", v)}
              loading={views.loading} error={views.error} placeholder="Search semantic views" emptyText="No semantic views match"
              disabled={editing} invalid={!!shown("viewFqn")} describedBy={shown("viewFqn") ? "sj-view-err" : "sj-view-help"}
            />
            {err("viewFqn", "sj-view-err") || <span className="help" id="sj-view-help">{editing ? "A job's view can't change; duplicate it to sync another." : "The Snowflake semantic view to keep in step."}</span>}
          </div>
          <div className="field">
            <TipLabel htmlFor="sj-id" tip="sync.jobId">Job id</TipLabel>
            <input
              id="sj-id" className="mono" value={jobId} readOnly={editing} placeholder="Chosen from the view"
              aria-invalid={!!shown("jobId") || undefined} aria-describedby={shown("jobId") ? "sj-id-err" : "sj-id-help"}
              onChange={(e) => { setIdEdited(true); set("jobId", e.target.value); }}
            />
            {err("jobId", "sj-id-err") || (
              <span className="help" id="sj-id-help">
                {editing ? "Names the task, so it can't change." : idEdited ? (
                  <>Your own id. <button type="button" className="link" onClick={() => setIdEdited(false)}>Use the generated one</button></>
                ) : "Generated from the view; edit to change. Names the task, so it can't change later."}
              </span>
            )}
          </div>
        </div>
      </fieldset>

      <fieldset className="form-section">
        <legend><span className="step" aria-hidden="true">2</span>Target</legend>
        {manual ? (
          <>
            {workspaces.error && (
              <div className="callout warn" role="status">
                <div><strong>Fabric isn&rsquo;t reachable from here</strong>, so the lists can&rsquo;t load ({workspaces.error}). Paste the ids, or a Fabric URL.</div>
              </div>
            )}
            <div className="field">
              <TipLabel htmlFor="sj-url" tip="sync.url">Paste a Fabric URL</TipLabel>
              <input
                id="sj-url" className="mono" value={pasted} onChange={(e) => paste(e.target.value)}
                placeholder="https://app.powerbi.com/groups/.../datasets/..." aria-describedby="sj-url-help"
              />
              <span className="help" id="sj-url-help">The semantic model&rsquo;s page in Power BI or Fabric; both ids are read from it.</span>
            </div>
            <div className="form-grid">
              <div className="field">
                <TipLabel htmlFor="sj-ws" tip="sync.workspace">Workspace id</TipLabel>
                <input id="sj-ws" className="mono" value={form.workspaceId} onChange={(e) => set("workspaceId", e.target.value)}
                  aria-invalid={!!shown("workspaceId") || undefined} aria-describedby={shown("workspaceId") ? "sj-ws-err" : undefined} />
                {err("workspaceId", "sj-ws-err")}
              </div>
              <div className="field">
                <TipLabel htmlFor="sj-model" tip="sync.model">Semantic model id</TipLabel>
                <input id="sj-model" className="mono" value={form.modelId} onChange={(e) => set("modelId", e.target.value)}
                  aria-invalid={!!shown("modelId") || undefined} aria-describedby={shown("modelId") ? "sj-model-err" : undefined} />
                {err("modelId", "sj-model-err")}
              </div>
            </div>
            {!workspaces.error && <button type="button" className="link" onClick={() => setManual(false)}>Choose from lists instead</button>}
          </>
        ) : (
          <>
            <div className="form-grid">
              <div className="field">
                <TipLabel htmlFor="sj-ws" tip="sync.workspace">Workspace</TipLabel>
                <Combobox
                  id="sj-ws" options={workspaceOptions} value={form.workspaceId}
                  onChange={(v) => { set("workspaceId", v); if (v !== form.workspaceId) set("modelId", ""); }}
                  loading={workspaces.loading} placeholder="Search workspaces" emptyText="No workspaces on a capacity match"
                  invalid={!!shown("workspaceId")} describedBy={shown("workspaceId") ? "sj-ws-err" : undefined}
                />
                {err("workspaceId", "sj-ws-err")}
              </div>
              <div className="field">
                <TipLabel htmlFor="sj-model" tip="sync.model">Semantic model</TipLabel>
                <Combobox
                  id="sj-model" options={modelOptions} value={form.modelId} onChange={(v) => set("modelId", v)}
                  loading={models.loading} error={models.error} disabled={!isGuid(form.workspaceId)}
                  placeholder={isGuid(form.workspaceId) ? "Search semantic models" : "Choose a workspace first"}
                  emptyText="No semantic models in this workspace"
                  invalid={!!shown("modelId")} describedBy={shown("modelId") ? "sj-model-err" : modelName ? "sj-model-id" : undefined}
                />
                {err("modelId", "sj-model-err") || (modelName && <span className="help mono" id="sj-model-id">{form.modelId}</span>)}
              </div>
            </div>
            <button type="button" className="link" onClick={() => setManual(true)}>Paste ids or a Fabric URL instead</button>
          </>
        )}
      </fieldset>

      <fieldset className="form-section">
        <legend><span className="step" aria-hidden="true">3</span>Schedule</legend>
        <SchedulePicker
          key={pickerKey ?? jobId}
          id="sj-schedule" value={schedule} defaultMinute={staggerMinute(jobId)}
          onChange={(s) => { setScheduleEdited(true); setPickerKey((k) => k ?? jobId); set("schedule", s); }}
          error={errors.schedule}
        />
      </fieldset>

      <fieldset className="form-section">
        <legend><span className="step" aria-hidden="true">4</span>Run settings</legend>
        <div className="form-grid">
          <div className="field">
            <TipLabel htmlFor="sj-wh" tip="sync.warehouse">Warehouse</TipLabel>
            <Combobox
              id="sj-wh" mono options={warehouseOptions} value={form.warehouse} onChange={(v) => set("warehouse", v)}
              loading={warehouses.loading} error={warehouses.error} placeholder="Search warehouses"
              invalid={!!shown("warehouse")} describedBy={shown("warehouse") ? "sj-wh-err" : "sj-wh-help"}
            />
            {err("warehouse", "sj-wh-err") || <span className="help" id="sj-wh-help">The warehouse the scheduled task runs on.</span>}
          </div>
        </div>
        <label className="check-card">
          <input type="checkbox" checked={form.isWriter} onChange={(e) => set("isWriter", e.target.checked)} aria-describedby={warnings.isWriter ? "sj-writer-warn" : undefined} />
          <span>
            <InfoTip tip="sync.writer"><strong>Writer</strong></InfoTip> &mdash; may write Power BI changes back to the semantic view.<br />
            <span className="help">A view can have only one writer job; every other job on it stays read-only.</span>
            {warnings.isWriter && <><br /><span className="field-warn" id="sj-writer-warn">{warnings.isWriter}</span></>}
          </span>
        </label>

        <details className="policy-details">
          <summary>Advanced: sync policy</summary>
          <p className="help">Only settings that differ from the defaults are saved with the job.</p>
          <div className="form-grid">
            <InfoTip tip="policy.auto_apply_pbi"><label className="check-row"><input type="checkbox" checked={policy.auto_apply_pbi} onChange={(e) => setPol("auto_apply_pbi", e.target.checked)} /> Apply Snowflake changes to Power BI without review</label></InfoTip>
            <InfoTip tip="policy.auto_apply_sv"><label className="check-row"><input type="checkbox" checked={policy.auto_apply_sv} onChange={(e) => setPol("auto_apply_sv", e.target.checked)} /> Apply Power BI changes to Snowflake without review (writer only)</label></InfoTip>
            <InfoTip tip="policy.refresh_after_write"><label className="check-row"><input type="checkbox" checked={policy.refresh_after_write} onChange={(e) => setPol("refresh_after_write", e.target.checked)} /> Refresh the model after writing to it</label></InfoTip>
            <div className="field">
              <TipLabel htmlFor="sj-drift" tip="policy.non_writer_drift">Power BI edits on a read-only job</TipLabel>
              <select id="sj-drift" value={policy.non_writer_drift} onChange={(e) => setPol("non_writer_drift", e.target.value as PolicyForm["non_writer_drift"])}>
                <option value="revert">Revert them to match Snowflake</option>
                <option value="keep">Keep them</option>
                <option value="hold">Hold them for review</option>
              </select>
            </div>
            <div className="field">
              <TipLabel htmlFor="sj-max" tip="policy.max_measures_per_run">Most measures changed per run</TipLabel>
              <input id="sj-max" type="number" min={1} step={1} value={Number.isNaN(policy.max_measures_per_run) ? "" : policy.max_measures_per_run}
                onChange={(e) => setPol("max_measures_per_run", e.target.value === "" ? NaN : Number(e.target.value))}
                aria-invalid={!!policyErrors.max_measures_per_run || undefined} aria-describedby={policyErrors.max_measures_per_run ? "sj-max-err" : "sj-max-help"} />
              {policyErrors.max_measures_per_run
                ? <span className="field-error error" id="sj-max-err">{policyErrors.max_measures_per_run}</span>
                : <span className="help" id="sj-max-help">A run that would change more stops and asks for review.</span>}
            </div>
            <div className="field">
              <TipLabel htmlFor="sj-tol" tip="policy.rel_tol">Numeric tolerance</TipLabel>
              <input id="sj-tol" type="number" min={0} step="any" value={Number.isNaN(policy.rel_tol) ? "" : policy.rel_tol}
                onChange={(e) => setPol("rel_tol", e.target.value === "" ? NaN : Number(e.target.value))}
                aria-invalid={!!policyErrors.rel_tol || undefined} aria-describedby={policyErrors.rel_tol ? "sj-tol-err" : "sj-tol-help"} />
              {policyErrors.rel_tol
                ? <span className="field-error error" id="sj-tol-err">{policyErrors.rel_tol}</span>
                : <span className="help" id="sj-tol-help">Relative difference below which two numbers count as equal.</span>}
            </div>
          </div>
          <table className="owner-table">
            <caption><InfoTip tip="owners">When both sides change the same thing</InfoTip></caption>
            <thead><tr><th scope="col">Change</th><th scope="col">Who wins</th></tr></thead>
            <tbody>{ATTRS.map(([attr, label]) => (
              <tr key={attr}>
                <th scope="row"><InfoTip tip={("owner." + attr) as TipKey}><label htmlFor={"sj-own-" + attr}>{label}</label></InfoTip></th>
                <td>
                  <select id={"sj-own-" + attr} value={policy.owners[attr]} onChange={(e) => setPol("owners", { ...policy.owners, [attr]: e.target.value as Owner })}>
                    {OWNERS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                  </select>
                </td>
              </tr>
            ))}</tbody>
          </table>
        </details>
      </fieldset>

      {checks && (
        <ul className="check-list" aria-label="Checks">
          {checks.map((c, i) => <li key={i} className={c.tone}><span className="sr-only">{c.tone === "ok" ? "Passed: " : c.tone === "warn" ? "Warning: " : "Problem: "}</span>{c.text}</li>)}
        </ul>
      )}
      {saveError && <div className="callout err" role="alert"><p className="error" style={{ margin: 0 }}>{saveError}</p></div>}

      <div className="form-actions">
        <InfoTip tip="sync.previewAfterSave">
          <label className="check-row preview-toggle">
            <input type="checkbox" checked={preview} onChange={(e) => setPreview(e.target.checked)} /> Run a preview after saving
          </label>
        </InfoTip>
        {onCancel && <button type="button" className="ghost" onClick={onCancel}>Cancel</button>}
        <InfoTip tip="sync.check"><button type="button" onClick={runChecks}>Check</button></InfoTip>
        <button type="submit" className="primary" disabled={saving || (attempted && blocked)}>
          {saving ? "Saving..." : editing ? "Save changes" : "Save job"}
        </button>
      </div>
      {attempted && blocked && <p className="help" role="status" style={{ textAlign: "right" }}>Fix the problems marked above to save.</p>}
    </form>
  );
}
