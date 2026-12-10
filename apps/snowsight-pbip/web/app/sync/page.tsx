// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { api } from "@/lib/api";
import { TTL, invalidate, useCached } from "@/lib/useCached";
import { Pending } from "@/components/Spinner";
import PageHeader from "@/components/PageHeader";
import EmptyState from "@/components/EmptyState";
import { LastRun, SyncDirection, SyncStats, SyncStatus } from "@/components/SyncBits";
import InfoTip from "@/components/InfoTip";
import SyncJobForm from "@/components/SyncJobForm";
import { describeSchedule, summariseJobs } from "@/lib/syncView";
import type { SyncJob } from "@/lib/sync";

const jobHref = (id: string) => "/sync/job?id=" + encodeURIComponent(id);

/** What a new job starts from: a job being duplicated (less its id), or a view named in the URL. */
function seedFor(jobs: SyncJob[], duplicate: string | null, fqn: string | null): Partial<SyncJob> | null {
  if (duplicate) {
    const from = jobs.find((j) => j.jobId === duplicate);
    if (from) return { viewFqn: from.viewFqn, workspaceId: from.workspaceId, modelId: from.modelId, schedule: from.schedule, warehouse: from.warehouse, policy: from.policy };
  }
  return fqn ? { viewFqn: fqn } : null;
}

function Sync() {
  const router = useRouter();
  const params = useSearchParams();
  const listed = useCached<{ jobs: SyncJob[]; globalPaused: boolean; installed: boolean }>("/api/sync/jobs", TTL.live);
  const jobs = listed.data?.jobs ?? null;
  const paused = listed.data?.globalPaused ?? false;
  const installed = listed.data?.installed ?? true;
  const [actError, setError] = useState<string | null>(null);
  const error = actError ?? (jobs ? null : listed.error);
  const [saved, setSaved] = useState<string | null>(null);
  /** The open form's starting fields, and a key so each opening starts fresh; null when closed. */
  const [draft, setDraft] = useState<{ seed: Partial<SyncJob>; key: number } | null>(null);
  const formRef = useRef<HTMLElement>(null);

  // A change here also changes what a job page shows, so both prefixes go ("/api/sync/job" covers both).
  const load = useCallback(() => { setError(null); invalidate("/api/sync/job"); }, []);

  const act = (body: Record<string, unknown>) =>
    api("/api/sync/state", body).then(load).catch((e: Error) => setError(e.message));

  const openForm = useCallback((seed: Partial<SyncJob> = {}) => {
    setSaved(null);
    setDraft((d) => ({ seed, key: (d?.key ?? 0) + 1 }));
    requestAnimationFrame(() => {
      formRef.current?.scrollIntoView({ block: "start", behavior: "smooth" });
      formRef.current?.querySelector<HTMLInputElement>("input:not([disabled])")?.focus();
    });
  }, []);

  const duplicate = params.get("duplicate");
  const fqn = params.get("fqn");
  const opened = useRef(false);
  useEffect(() => {
    if (opened.current || !jobs) return;
    const seed = seedFor(jobs, duplicate, fqn);
    if (seed) {
      opened.current = true;
      openForm(seed);
    }
  }, [jobs, duplicate, fqn, openForm]);

  const onSaved = (jobId: string, preview: boolean) => {
    if (preview) {
      router.push(jobHref(jobId) + "&preview=1");
      return;
    }
    setDraft(null);
    setSaved(jobId);
    load();
  };

  const summary = jobs ? summariseJobs(jobs) : null;
  const firstReview = jobs?.find((j) => j.openReview > 0);
  const showForm = installed && jobs !== null && (draft !== null || jobs.length === 0);

  return (
    <div className="page">
      <PageHeader
        title="Sync"
        crumbs={[{ label: "Home", href: "/" }, { label: "Sync" }]}
        subtitle="Keep Snowflake semantic views and Power BI semantic models in step, on a schedule, with a review queue for anything that needs a person."
        actions={installed && <>
          <InfoTip tip="job.pauseAll">
            <button type="button" onClick={() => act({ action: paused ? "RESUME_ALL" : "PAUSE_ALL" })}>{paused ? "Resume all jobs" : "Pause all jobs"}</button>
          </InfoTip>
          <button type="button" className="primary" onClick={() => openForm()}>New job</button>
        </>}
      />

      {!installed && (
        <div className="callout warn" role="status">
          <img src="/brand/icons/security.png" alt="" />
          <div>
            <strong>Sync is not installed in this schema, or this role cannot read it.</strong><br />
            Run <code>sql/sync.sql</code> (its header lists the steps), then grant <code>PBIPGEN_SYNC_VIEWER</code> to your role.
            See <Link href="/help#sync-not-installed">Help: Sync is not installed</Link>.
          </div>
        </div>
      )}
      {error && <div className="callout err" role="alert"><p className="error" style={{ margin: 0 }}>{error}</p></div>}
      {paused && (
        <div className="callout warn" role="status">
          <img src="/brand/icons/process.png" alt="" />
          <div className="callout-body">
            <span><strong>All sync jobs are paused.</strong> No scheduled run will change either side until you resume.</span>
            <button type="button" className="ghost" onClick={() => act({ action: "RESUME_ALL" })}>Resume all</button>
          </div>
        </div>
      )}
      {!paused && summary && summary.openReview > 0 && (
        <div className="callout" role="status">
          <img src="/brand/icons/check.png" alt="" />
          <div className="callout-body">
            <span>
              <strong>{summary.openReview} open review {summary.openReview === 1 ? "item waits" : "items wait"} for a decision.</strong>{" "}
              Changes that conflict or cannot be translated are held until someone approves or rejects them.
            </span>
            {firstReview && <Link className="btn outline" href={jobHref(firstReview.jobId)}>Review now</Link>}
          </div>
        </div>
      )}
      {saved && <div className="callout ok"><span>Job <strong className="mono">{saved}</strong> saved and scheduled.</span></div>}

      {!jobs && !error && <Pending>Loading sync jobs...</Pending>}
      {summary && summary.total > 0 && <SyncStats summary={summary} />}

      {installed && jobs && jobs.length === 0 && (
        <div className="card">
          <EmptyState icon="refresh" title="No sync jobs yet">
            A job keeps one semantic view and one Power BI semantic model in step. Fill in the form below to create the first, or open a view and choose &ldquo;Sync this view&rdquo;.
          </EmptyState>
        </div>
      )}

      {jobs && jobs.length > 0 && (
        <section className="card flush" aria-label="Sync jobs">
          <div className="table-wrap">
            <table className="sync-table">
              <thead><tr><th>Job</th><th className="col-direction"><InfoTip tip="list.direction">Direction</InfoTip></th><th><InfoTip tip="list.schedule">Schedule</InfoTip></th><th>Last run</th><th><InfoTip tip="list.review">Review</InfoTip></th><th><InfoTip tip="list.status">Status</InfoTip></th><th><span className="sr-only">Actions</span></th></tr></thead>
              <tbody>{jobs.map((j) => (
                <tr key={j.jobId}>
                  <td>
                    <Link className="job-link" href={jobHref(j.jobId)}>{j.jobId}</Link>
                    <span className="job-sub mono">{j.viewFqn}</span>
                  </td>
                  <td className="col-direction"><SyncDirection isWriter={j.isWriter} /></td>
                  <td className="col-schedule" title={j.schedule}>{describeSchedule(j.schedule)}</td>
                  <td><LastRun run={j.lastRun} /></td>
                  <td>{j.openReview > 0 ? <span className="count-badge" aria-label={j.openReview + " open"}>{j.openReview}</span> : <span className="muted">—</span>}</td>
                  <td><SyncStatus status={j.status} failures={j.failures} /></td>
                  <td className="cell-actions">
                    <button type="button" className="ghost" onClick={() => act({ action: j.status === "PAUSED" ? "RESUME" : "PAUSE", jobId: j.jobId })}>
                      {j.status === "PAUSED" ? "Resume" : "Pause"}
                    </button>
                    <button type="button" className="ghost" aria-label={"Duplicate " + j.jobId} onClick={() => openForm(seedFor(jobs, j.jobId, null) ?? {})}>
                      Duplicate
                    </button>
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        </section>
      )}

      {showForm && (
        <section className="card" aria-labelledby="new-job" ref={formRef}>
          <h2 id="new-job">New job</h2>
          <SyncJobForm
            key={draft?.key ?? 0}
            mode="create"
            initial={draft?.seed}
            jobs={jobs}
            onSaved={onSaved}
            onCancel={jobs.length > 0 ? () => setDraft(null) : undefined}
          />
        </section>
      )}
    </div>
  );
}

export default function SyncPage() {
  return <Suspense fallback={<Pending>Loading sync jobs...</Pending>}><Sync /></Suspense>;
}
