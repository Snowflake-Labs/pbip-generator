// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { TTL, invalidate, useCached } from "@/lib/useCached";
import { Pending } from "@/components/Spinner";
import PageHeader from "@/components/PageHeader";
import EmptyState from "@/components/EmptyState";
import FieldDiff from "@/components/FieldDiff";
import { LastRun, SyncDirection, SyncStatus } from "@/components/SyncBits";
import InfoTip, { TipLabel } from "@/components/InfoTip";
import { formatRun, fromCron, nextRuns } from "@/lib/schedule";
import { relativeTime } from "@/lib/time";
import { viewHref } from "@/lib/journey";
import { describeSchedule, statusLabel, statusTone } from "@/lib/syncView";
import type { AuditRow, ReviewItem, RunRow, SyncJob, SyncResult } from "@/lib/sync";

// Only shown in edit mode, so it is not part of the page's first load.
const SyncJobForm = dynamic(() => import("@/components/SyncJobForm"), { loading: () => <Pending>Loading form...</Pending> });

type History = { runs: RunRow[]; audit: AuditRow[]; baseVersions: number[] };
type Detail = { job: SyncJob | null; globalPaused: boolean; installed: boolean; review: ReviewItem[]; history: History };

function upcoming(schedule: string): string[] {
  const tz = fromCron(schedule).tz;
  return nextRuns(schedule, 3).map((d) => formatRun(d, tz));
}

function Job() {
  const params = useSearchParams();
  const id = params.get("id") ?? "";
  const wantPreview = params.get("preview") === "1";
  const [editing, setEditing] = useState(false);
  const [plan, setPlan] = useState<SyncResult | null>(null);
  const [reason, setReason] = useState("");
  const [actError, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // One request for the job, its review queue and its history. The job list is only for the edit form's
  // writer-conflict check, so it is fetched when the form opens.
  const detail = useCached<Detail>(id ? "/api/sync/job?jobId=" + encodeURIComponent(id) : null, TTL.live);
  const listed = useCached<{ jobs: SyncJob[] }>(editing ? "/api/sync/jobs" : null, TTL.live);
  const job = detail.data ? detail.data.job : undefined;
  const review = detail.data?.review ?? [];
  const hist = detail.data?.history ?? null;
  const error = actError ?? (detail.data ? null : detail.error);
  const reloadDetail = detail.reload;

  // Every action can change the job, its queue and its history; the jobs list (and the home summary) too.
  const load = useCallback(() => {
    void reloadDetail();
    invalidate("/api/sync/jobs");
  }, [reloadDetail]);

  const guard = (p: Promise<unknown>) => {
    setBusy(true);
    setError(null);
    return p.catch((e: Error) => setError(e.message)).finally(() => { setBusy(false); load(); });
  };
  const preview = () => guard(api<SyncResult>("/api/sync/plan", { jobId: id }).then(setPlan));
  const runNow = (mode: "RUN" | "ADOPT") => guard(api<SyncResult>("/api/sync/run", { jobId: id, mode }).then(setPlan));
  const decide = (item: ReviewItem, decision: "APPROVED" | "REJECTED", take?: "sv" | "pbi") =>
    guard(api("/api/sync/decide", { itemIds: [item.itemId], decision, reason, ...(take ? { take } : {}) }));
  const back = (version: number) => guard(api("/api/sync/rollback", { jobId: id, version }));
  const setState = (action: "PAUSE" | "RESUME" | "UNLOCK") => guard(api("/api/sync/state", { action, jobId: id }));

  // Arriving from a save with "Run a preview after saving" ticked: plan once the job is known to exist.
  const autoPreviewed = useRef(false);
  useEffect(() => {
    if (!wantPreview || !job || autoPreviewed.current) return;
    autoPreviewed.current = true;
    void preview();
  });

  const onSaved = (_jobId: string, runPreview: boolean) => {
    setEditing(false);
    if (runPreview) void preview();
    else load();
  };

  const next = useMemo(() => (job && job.status !== "PAUSED" ? upcoming(job.schedule) : []), [job]);

  const crumbs = [{ label: "Home", href: "/" }, { label: "Sync", href: "/sync" }, { label: id || "Job", mono: !!id }];
  if (!id) return <div className="page"><PageHeader title="Sync job" crumbs={crumbs} /><div className="card"><EmptyState icon="launch" title="No job selected">Open a job from the <Link href="/sync">Sync page</Link>.</EmptyState></div></div>;
  if (job === null) {
    return (
      <div className="page">
        <PageHeader title={"Sync job " + id} crumbs={crumbs} />
        <div className="card"><EmptyState icon="refresh" title="Job not found">No sync job is called <span className="mono">{id}</span>, or this role cannot see it. <Link href="/sync">Back to Sync</Link>.</EmptyState></div>
      </div>
    );
  }
  const openItems = review.filter((r) => r.state === "OPEN");
  const latestBase = hist?.baseVersions.length ? Math.max(...hist.baseVersions) : null;

  return (
    <div className="page">
      <PageHeader
        title={"Sync job " + id}
        crumbs={crumbs}
        subtitle={job && <span className="job-heading-meta"><SyncStatus status={job.status} failures={job.failures} explain /><SyncDirection isWriter={job.isWriter} explain /></span>}
        actions={<>
          <Link className="btn outline" href={"/sync?duplicate=" + encodeURIComponent(id)}>Duplicate</Link>
          <button type="button" disabled={busy || !job} onClick={() => setEditing(true)}>Edit</button>
          <InfoTip tip="job.preview"><button type="button" disabled={busy} onClick={preview}>Preview</button></InfoTip>
          <InfoTip tip="job.runNow"><button type="button" className="primary" disabled={busy} onClick={() => runNow("RUN")}>Run now</button></InfoTip>
        </>}
      />
      {error && <div className="callout err" role="alert"><p className="error" style={{ margin: 0 }}>{error}</p></div>}

      <section className="card" aria-labelledby="ov">
        <h2 id="ov">Overview</h2>
        {job === undefined && <div className="skeleton lg" />}
        {job && editing && (
          <SyncJobForm mode="edit" initial={job} jobs={listed.data?.jobs ?? [job]} onSaved={onSaved} onCancel={() => setEditing(false)} />
        )}
        {job && !editing && (
          <dl className="summary">
            <dt>Semantic view</dt>
            <dd><Link className="mono" href={viewHref(job.viewFqn, "model")}>{job.viewFqn}</Link></dd>
            <dt>Direction</dt>
            <dd>{job.isWriter ? "Two-way: Power BI changes may be written back to the view" : "One-way: the view is never changed"}</dd>
            <dt>Workspace</dt>
            <dd className="mono">{job.workspaceId}</dd>
            <dt>Semantic model</dt>
            <dd className="mono">{job.modelId}</dd>
            <dt>Schedule</dt>
            <dd>
              {describeSchedule(job.schedule)} <span className="muted mono schedule-raw">{job.schedule}</span>
              {next.length > 0 && <span className="next-runs">Next: {next.join(" · ")}</span>}
            </dd>
            <dt>Warehouse</dt>
            <dd className="mono">{job.warehouse}</dd>
            <dt>Last run</dt>
            <dd><LastRun run={job.lastRun} /></dd>
            {job.statusDetail && <><dt>Status detail</dt><dd className="status-detail">{job.statusDetail}</dd></>}
          </dl>
        )}
        {!editing && <div className="job-controls">
          {job && (
            <InfoTip tip="job.pause">
              <button type="button" disabled={busy} onClick={() => setState(job.status === "PAUSED" ? "RESUME" : "PAUSE")}>
                {job.status === "PAUSED" ? "Resume job" : "Pause job"}
              </button>
            </InfoTip>
          )}
          <InfoTip tip="job.adopt"><button type="button" disabled={busy} onClick={() => runNow("ADOPT")}>Adopt baseline</button></InfoTip>
          <InfoTip tip="job.unlock"><button type="button" className="ghost" disabled={busy} onClick={() => setState("UNLOCK")}>Unlock</button></InfoTip>
        </div>}
      </section>

      {busy && !plan && <div className="card"><Pending>Working...</Pending></div>}
      {plan && (
        <section className="card" aria-label="Plan">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <h2>Plan</h2>
            <span className={"chip " + statusTone(plan.status)}>{statusLabel(plan.status)}</span>
          </div>
          <div className="stat-pills sync-stats">
            <div className="stat"><span className="n">{plan.to_pbi}</span><span className="l"><InfoTip tip="plan.toPbi">To Power BI</InfoTip></span></div>
            <div className="stat"><span className="n">{plan.to_sv}</span><span className="l"><InfoTip tip="plan.toSv">To Snowflake</InfoTip></span></div>
            <div className={"stat" + (plan.review ? " warning" : "")}><span className="n">{plan.review}</span><span className="l"><InfoTip tip="plan.review">Review</InfoTip></span></div>
            <div className={"stat" + (plan.held ? " error" : "")}><span className="n">{plan.held}</span><span className="l"><InfoTip tip="plan.held">Held</InfoTip></span></div>
          </div>
          <span className="sr-only">Review: {plan.review}</span>
          {plan.detail && <p className="muted">{plan.detail}</p>}
          {plan.skipped.length > 0 && <div className="callout warn"><span><InfoTip tip="plan.skipped"><strong>Skipped</strong></InfoTip>: {plan.skipped.join("; ")}</span></div>}
          {(["review", "held"] as const).map((g) => {
            const items = plan.items.filter((i) => i.group === g);
            if (items.length === 0) return null;
            return (
              <div key={g} className="plan-group">
                <h3>{g === "review" ? "Needs review" : "Held"}</h3>
                {items.map((i, n) => (
                  <FieldDiff key={n} kind={i.key[0]} identity={i.key[1]} attr={i.key[2]} base={i.base} sv={i.sv} pbi={i.pbi} detail={i.detail} tone={g === "held" ? "error" : "warning"} />
                ))}
              </div>
            );
          })}
        </section>
      )}

      <section className="card" aria-labelledby="rq">
        <div className="row" style={{ justifyContent: "space-between" }}>
          <h2 id="rq"><InfoTip tip="plan.review">Review queue</InfoTip></h2>
          {openItems.length > 0 && <span className="count-badge">{openItems.length}</span>}
        </div>
        {openItems.length === 0 && <EmptyState icon="check" title="Nothing to review">Changes that conflict or cannot be translated wait here for a decision.</EmptyState>}
        {openItems.length > 0 && (
          <div className="field">
            <TipLabel htmlFor="reason" tip="job.reason">Reason</TipLabel>
            <input id="reason" value={reason} onChange={(e) => setReason(e.target.value)} />
            <span className="help">Recorded in the audit log. Required to approve an item that cannot be translated.</span>
          </div>
        )}
        {openItems.map((r) => (
          <div key={r.itemId} className="review-card">
            <FieldDiff kind={r.fieldKind} identity={r.fieldIdentity} attr={r.fieldAttr} base={r.base} sv={r.sv} pbi={r.pbi} detail={statusLabel(r.kind) + ": " + r.reason} tone="warning" />
            <div className="row-actions">
              {r.kind === "CONFLICT" ? (
                <>
                  <button type="button" className="primary" disabled={busy} onClick={() => decide(r, "APPROVED", "sv")}>Keep Snowflake</button>
                  <button type="button" className="primary" disabled={busy} onClick={() => decide(r, "APPROVED", "pbi")}>Keep Power BI</button>
                </>
              ) : (
                <button type="button" className="primary" disabled={busy} onClick={() => decide(r, "APPROVED")}>Approve</button>
              )}
              <button type="button" disabled={busy} onClick={() => decide(r, "REJECTED")}>Reject</button>
            </div>
          </div>
        ))}
      </section>

      <section className="card" aria-labelledby="runs">
        <h2 id="runs">Runs</h2>
        {!hist && <div className="skeleton lg" />}
        {hist && hist.runs.length === 0 && <p className="muted">No runs yet. Use Preview to see what the first run would do.</p>}
        {hist && hist.runs.length > 0 && (
          <div className="table-wrap"><table>
            <thead><tr><th>Run</th><th><InfoTip tip="job.runMode">Mode</InfoTip></th><th>Status</th><th>By</th><th>When</th></tr></thead>
            <tbody>{hist.runs.map((r) => (
              <tr key={r.runId}>
                <td className="mono">{r.runId}</td>
                <td>{statusLabel(r.mode)}</td>
                <td><span className={"chip " + statusTone(r.status)}>{statusLabel(r.status)}</span></td>
                <td className="mono">{r.triggeredBy}</td>
                <td title={r.startedAt}>{relativeTime(r.startedAt)}</td>
              </tr>
            ))}</tbody>
          </table></div>
        )}
      </section>

      {hist && hist.baseVersions.length > 0 && (
        <section className="card" aria-labelledby="rb">
          <h2 id="rb"><InfoTip tip="job.rollback">Roll back</InfoTip></h2>
          <p className="muted">Re-bases the job on an earlier snapshot; the next run re-plans from it. Neither side is rewritten.</p>
          <ul className="version-list">{[...hist.baseVersions].sort((a, b) => b - a).map((v) => (
            <li key={v}>
              <span className="mono">Version {v}</span>
              {v === latestBase
                ? <span className="chip ok">Current</span>
                : <button type="button" className="ghost" disabled={busy} onClick={() => back(v)} aria-label={"Roll back to version " + v}>Roll back</button>}
            </li>
          ))}</ul>
        </section>
      )}

      <section className="card" aria-labelledby="au">
        <h2 id="au">Audit</h2>
        {hist && hist.audit.length === 0 && <p className="muted">No audit events yet.</p>}
        {hist && hist.audit.length > 0 && (
          <div className="table-wrap"><table>
            <thead><tr><th>Event</th><th>Actor</th><th><InfoTip tip="job.auditRole">Role</InfoTip></th><th>When</th></tr></thead>
            <tbody>{hist.audit.map((a, i) => (
              <tr key={i}><td>{statusLabel(a.event)}</td><td className="mono">{a.actor}</td><td className="mono">{a.actorRole}</td><td title={a.at}>{relativeTime(a.at)}</td></tr>
            ))}</tbody>
          </table></div>
        )}
      </section>
    </div>
  );
}

export default function SyncJobPage() {
  return <Suspense fallback={<Pending>Loading sync job...</Pending>}><Job /></Suspense>;
}
