// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { randomUUID } from "node:crypto";
import { AppError } from "./errors";
import { redactor } from "./redact";

export interface JobError {
  status: number;
  code: string;
  message: string;
}

export type StageState = "pending" | "running" | "done" | "skipped" | "failed";

export interface Stage {
  name: string;
  state: StageState;
  /** How long the stage ran, so far when it is still running; null before it starts. */
  ms: number | null;
}

export type JobView<T> = (
  | { state: "running" }
  | { state: "done"; result: T }
  | { state: "failed"; error: JobError }
) & { stages: Stage[]; elapsedMs: number };

/** Reports progress through named stages; the stages a job declares show as pending until they run. */
export interface Tracker {
  run<T>(stage: string, work: () => Promise<T>): Promise<T>;
  skip(stage: string): void;
}

/** A tracker that records nothing, for callers outside a job. */
export const untracked: Tracker = { run: (_stage, work) => work(), skip: () => undefined };

interface TrackedStage {
  name: string;
  state: StageState;
  startedAt: number | null;
  endedAt: number | null;
}

type Outcome =
  | { state: "running" }
  | { state: "done"; raw: unknown; result: unknown }
  | { state: "failed"; error: JobError };

interface Job {
  owner: string;
  kind: string;
  startedAt: number;
  finishedAt: number | null;
  stages: TrackedStage[];
  outcome: Outcome;
  cookie: () => string | null;
}

const KEEP_MS = 30 * 60_000;
const MAX_JOBS = 100;
const jobs = new Map<string, Job>();

function evict(now: number): void {
  for (const [id, job] of jobs) {
    if (job.finishedAt !== null && now - job.finishedAt > KEEP_MS) jobs.delete(id);
  }
  while (jobs.size >= MAX_JOBS) {
    const oldest = [...jobs].find(([, j]) => j.finishedAt !== null)?.[0] ?? jobs.keys().next().value;
    if (oldest === undefined) break;
    jobs.delete(oldest);
  }
}

function trackerFor(job: Job): Tracker {
  const stage = (name: string): TrackedStage => {
    let found = job.stages.find((s) => s.name === name);
    if (!found) {
      found = { name, state: "pending", startedAt: null, endedAt: null };
      job.stages.push(found);
    }
    return found;
  };
  return {
    async run(name, work) {
      const s = stage(name);
      s.state = "running";
      s.startedAt = Date.now();
      try {
        const value = await work();
        s.state = "done";
        return value;
      } catch (error) {
        s.state = "failed";
        throw error;
      } finally {
        s.endedAt = Date.now();
      }
    },
    skip(name) {
      stage(name).state = "skipped";
    },
  };
}

/**
 * Runs `fn` detached from the request that started it. The SPCS gateway cuts a single request at about
 * 60-90s, so long work returns a job id at once and the browser polls `getJob`. `present` turns the raw
 * result into what the browser sees; the raw result stays here for `jobResult`. Jobs live in memory in
 * this service instance and are lost on restart.
 */
export function startJob<R>(
  owner: string,
  kind: string,
  cookie: () => string | null,
  stages: string[],
  fn: (tracker: Tracker) => Promise<R>,
  present: (raw: R) => unknown = (raw) => raw,
): string {
  const now = Date.now();
  evict(now);
  const id = randomUUID();
  const job: Job = {
    owner,
    kind,
    startedAt: now,
    finishedAt: null,
    stages: stages.map((name) => ({ name, state: "pending", startedAt: null, endedAt: null })),
    outcome: { state: "running" },
    cookie,
  };
  jobs.set(id, job);
  let work: Promise<R>;
  try {
    work = fn(trackerFor(job));
  } catch (error) {
    work = Promise.reject(error);
  }
  work.then(
    (raw) => {
      job.outcome = { state: "done", raw, result: present(raw) };
      job.finishedAt = Date.now();
    },
    (error: unknown) => {
      if (!(error instanceof AppError)) {
        console.error("INTERNAL " + redactor.redact(error instanceof Error ? (error.stack ?? error.message) : String(error)));
      }
      job.outcome = error instanceof AppError
        ? { state: "failed", error: { status: error.status, code: error.code, message: error.message } }
        : { state: "failed", error: { status: 500, code: "INTERNAL", message: "Unexpected server error." } };
      job.finishedAt = Date.now();
    },
  );
  return id;
}

function view(job: Job): JobView<unknown> {
  const now = Date.now();
  const stages = job.stages.map((s) => ({
    name: s.name,
    state: s.state,
    ms: s.startedAt === null ? null : (s.endedAt ?? now) - s.startedAt,
  }));
  const elapsedMs = (job.finishedAt ?? now) - job.startedAt;
  const o = job.outcome;
  if (o.state === "done") return { state: "done", result: o.result, stages, elapsedMs };
  if (o.state === "failed") return { state: "failed", error: o.error, stages, elapsedMs };
  return { state: "running", stages, elapsedMs };
}

/** The job's state, only for the identity that started it. */
export function getJob(id: string, owner: string): { view: JobView<unknown>; cookie: () => string | null } {
  const job = jobs.get(id);
  if (!job || job.owner !== owner) {
    throw new AppError(404, "JOB_NOT_FOUND", "This job is no longer tracked (the service may have restarted). Check the Fabric workspace for the result.");
  }
  return { view: view(job), cookie: job.cookie };
}

/** The raw result of a finished job of `kind` started by `owner`, or null. */
export function jobResult<R>(id: string, owner: string, kind: string): R | null {
  const job = jobs.get(id);
  if (!job || job.owner !== owner || job.kind !== kind || job.outcome.state !== "done") return null;
  return job.outcome.raw as R;
}
