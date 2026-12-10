// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import type { JobSummary } from "@/lib/syncView";
import { statusLabel, statusTone } from "@/lib/syncView";
import { relativeTime } from "@/lib/time";
import type { SyncJob } from "@/lib/sync";
import InfoTip from "@/components/InfoTip";
import { statusTip, type TipKey } from "@/lib/helpText";

/** A status chip with a coloured dot, so the state reads at a glance; `explain` says what it means on hover. */
export function SyncStatus({ status, failures = 0, explain = false }: { status: string; failures?: number; explain?: boolean }) {
  const tone = statusTone(status);
  const tip = explain ? statusTip(status) : undefined;
  return (
    <span className="sync-status">
      <InfoTip text={tip?.text} more={tip?.more}>
        <span className={"chip " + tone}>
          <span className={"status-dot " + tone} aria-hidden="true" />
          {statusLabel(status)}
        </span>
      </InfoTip>
      {failures > 0 && <span className="muted"> · {failures} {failures === 1 ? "failure" : "failures"}</span>}
    </span>
  );
}

/** Which way a job syncs: a writer may also change the semantic view. */
export function SyncDirection({ isWriter, explain = false }: { isWriter: boolean; explain?: boolean }) {
  return (
    <InfoTip
      text={!explain ? undefined : isWriter ? "Writer: Power BI changes may be written back to the semantic view, with review unless auto-apply is on." : "Read-only: Snowflake changes flow to Power BI; the semantic view is never changed."}
      more="writer-vs-read-only"
    >
      <span
        className={"sync-direction" + (isWriter ? " writer" : "")}
        role="img"
        aria-label={isWriter ? "Two-way: Snowflake and Power BI" : "One-way: Snowflake to Power BI"}
      >
        <span aria-hidden="true">Snowflake {isWriter ? "⇄" : "→"} Power BI</span>
      </span>
    </InfoTip>
  );
}

/** The last run, relative, with its status; "Never" when the job has not run. */
export function LastRun({ run }: { run: SyncJob["lastRun"] }) {
  if (!run) return <span className="muted">Never</span>;
  return (
    <span className="last-run">
      <span title={run.startedAt}>{relativeTime(run.startedAt)}</span>
      <span className={"chip " + statusTone(run.status)}>{statusLabel(run.status)}</span>
    </span>
  );
}

export function SyncStats({ summary }: { summary: JobSummary }) {
  const tiles: [string, number, string, TipKey][] = [
    ["Jobs", summary.total, "", "stats.total"],
    ["Active", summary.active, "ok", "stats.active"],
    ["Paused", summary.paused, summary.paused ? "warning" : "", "stats.paused"],
    ["Need attention", summary.failing, summary.failing ? "error" : "", "stats.failing"],
    ["Open reviews", summary.openReview, summary.openReview ? "info" : "", "stats.openReview"],
  ];
  return (
    <div className="stat-pills sync-stats">
      {tiles.map(([label, n, tone, tip]) => (
        <div key={label} className={"stat " + tone}>
          <span className="n">{n}</span>
          <span className="l"><InfoTip tip={tip}>{label}</InfoTip></span>
        </div>
      ))}
    </div>
  );
}
