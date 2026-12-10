// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { describeCron } from "./schedule";
import type { SyncJob } from "./sync";

export type Tone = "ok" | "warning" | "error" | "info";

const TONES: Record<string, Tone> = {
  ACTIVE: "ok", OK: "ok", NOOP: "ok", APPLIED: "ok", APPROVED: "ok", ADOPT: "ok",
  PAUSED: "warning", SKIPPED: "warning", RETRY: "warning", BLOCKED: "warning", NEEDS_ADOPTION: "warning", OPEN: "warning",
  FAILED: "error", ORPHANED: "error", REJECTED: "error", ERROR: "error",
};

/** Every status the app knows a tone for; Help explains each one. */
export const KNOWN_STATUSES = Object.keys(TONES);

/** The chip tone for a job, run or review status; anything unrecognised is neutral information. */
export function statusTone(status: string): Tone {
  return TONES[status.toUpperCase()] ?? "info";
}

/** Sentence case for an upper-case status: NEEDS_ADOPTION becomes "Needs adoption". */
export function statusLabel(status: string): string {
  const words = status.toLowerCase().replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** A Snowflake task schedule in plain words; the raw text when it is not one of the form's presets. */
export const describeSchedule = describeCron;

/** A job needs attention when it is orphaned, failing, or its last run failed. */
export function needsAttention(job: SyncJob): boolean {
  return job.status === "ORPHANED" || job.status === "FAILED" || job.failures > 0 || job.lastRun?.status === "FAILED";
}

export interface JobSummary {
  total: number;
  active: number;
  paused: number;
  failing: number;
  openReview: number;
}

export function summariseJobs(jobs: SyncJob[]): JobSummary {
  return {
    total: jobs.length,
    active: jobs.filter((j) => j.status === "ACTIVE").length,
    paused: jobs.filter((j) => j.status === "PAUSED").length,
    failing: jobs.filter(needsAttention).length,
    openReview: jobs.reduce((n, j) => n + (j.openReview || 0), 0),
  };
}
