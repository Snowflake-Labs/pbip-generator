// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import EmptyState from "@/components/EmptyState";
import { TTL, useCached } from "@/lib/useCached";
import { loadRecent, type RecentView } from "@/lib/recent";
import { viewHref } from "@/lib/journey";
import { relativeTime } from "@/lib/time";
import { LastRun, SyncDirection, SyncStats, SyncStatus } from "@/components/SyncBits";
import { needsAttention, statusLabel, summariseJobs } from "@/lib/syncView";
import type { SyncJob } from "@/lib/sync";

export function ChooseViewButton() {
  return (
    <button
      className="primary"
      onClick={() => {
        const el = document.querySelector<HTMLInputElement>('input[aria-label="Search semantic views"]');
        el?.scrollIntoView({ block: "center" });
        el?.focus();
      }}
    >
      Choose a semantic view
    </button>
  );
}

export function RecentViews() {
  const [items, setItems] = useState<RecentView[] | null>(null);
  useEffect(() => setItems(loadRecent()), []);
  if (!items) return <div className="skeleton lg" aria-hidden="true" />;
  if (items.length === 0) return <EmptyState icon="view" title="No recent views">Views you open will appear here for quick access.</EmptyState>;
  return (
    <ul className="recent-list">
      {items.map((r) => (
        <li key={r.fqn}>
          <Link href={viewHref(r.fqn, "model")}>
            <img src="/brand/view.png" alt="" width={20} height={18} />
            <span className="recent-name mono">{r.fqn}</span>
            <span className="muted" style={{ marginLeft: "auto" }} title={new Date(r.at).toLocaleString()}>{relativeTime(r.at)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

interface Row { workspace: string; item: string; type: string; version: number; publishedAt: string; publishedBy: string }

export function RecentPublishes() {
  // The same key as the History page's unfiltered load, so either page warms the other.
  const { data: listed, error } = useCached<{ records: Row[] }>("/api/history?", TTL.live);
  const rows = listed ? listed.records.slice(0, 5) : null;
  if (error && !rows) return <p className="muted">Publish history is unavailable: {error}</p>;
  if (!rows) return <div className="skeleton lg" aria-hidden="true" />;
  if (rows.length === 0) return <EmptyState icon="launch" title="Nothing published yet">Models you publish to Fabric will be listed here.</EmptyState>;
  return (
    <ul className="recent-list">
      {rows.map((r, i) => (
        <li key={i}>
          <Link href="/history">
            <img src="/brand/icons/models.png" alt="" width={20} height={20} />
            <span><span className="recent-name">{r.item}</span><br /><span className="muted">{r.workspace} · {r.publishedBy}</span></span>
            <span className="muted" style={{ marginLeft: "auto" }} title={r.publishedAt}>{relativeTime(r.publishedAt)}</span>
          </Link>
        </li>
      ))}
    </ul>
  );
}

export function SyncSummary() {
  const { data, error } = useCached<{ jobs: SyncJob[]; installed: boolean; globalPaused: boolean }>("/api/sync/jobs", TTL.live);
  if (error && !data) return <p className="muted">Sync status is unavailable: {error}</p>;
  if (!data) return <div className="skeleton lg" aria-hidden="true" />;
  if (!data.installed) return <p className="muted">Sync is not installed in this schema. <Link href="/sync">See how to set it up</Link>.</p>;
  if (data.jobs.length === 0) {
    return <EmptyState icon="refresh" title="No sync jobs">Keep a semantic view and a Power BI model in step on a schedule. <Link href="/sync">Create a sync job</Link>.</EmptyState>;
  }
  // Jobs that need a person come first; the order is otherwise the job id order from the API.
  const rows = [...data.jobs].sort((a, b) => Number(needsAttention(b) || b.openReview > 0) - Number(needsAttention(a) || a.openReview > 0)).slice(0, 5);
  return (
    <>
      {data.globalPaused && <div className="callout warn"><span><strong>All sync jobs are paused.</strong></span></div>}
      <SyncStats summary={summariseJobs(data.jobs)} />
      <ul className="recent-list sync-home-list">
        {rows.map((j) => (
          <li key={j.jobId}>
            <Link href={"/sync/job?id=" + encodeURIComponent(j.jobId)} aria-label={"Sync job " + j.jobId + ", " + statusLabel(j.status) + (j.openReview ? ", " + j.openReview + " to review" : "")}>
              <img src="/brand/icons/refresh.png" alt="" width={20} height={20} />
              <span style={{ minWidth: 0 }}><span className="recent-name">{j.jobId}</span><br /><span className="recent-view">{j.viewFqn}</span></span>
              <span className="recent-meta">
                <SyncDirection isWriter={j.isWriter} />
                <LastRun run={j.lastRun} />
                {j.openReview > 0 && <span className="count-badge" title="Open review items">{j.openReview}</span>}
                <SyncStatus status={j.status} failures={j.failures} />
              </span>
            </Link>
          </li>
        ))}
      </ul>
      {data.jobs.length > rows.length && <p className="muted" style={{ margin: "var(--s-3) 0 0" }}>{data.jobs.length - rows.length} more on the <Link href="/sync">Sync page</Link>.</p>}
    </>
  );
}
