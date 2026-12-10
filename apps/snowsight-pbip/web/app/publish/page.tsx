// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { loadChoice, overridesBody } from "@/lib/storageState";
import { api } from "@/lib/api";
import Link from "next/link";
import Spinner, { Pending } from "@/components/Spinner";
import PageHeader from "@/components/PageHeader";
import Stepper from "@/components/Stepper";
import InfoTip, { TipLabel } from "@/components/InfoTip";
import WizardFooter, { type FooterAction } from "@/components/WizardFooter";
import { journeySteps, viewHref } from "@/lib/journey";

interface Workspace { id: string; name: string }
interface Connection { id: string; name: string; path: string }
interface Diagnostic { code: string; severity: string; subject: string; message: string }
interface Plan {
  name: string; created: boolean; aborted: boolean; diagnostics: Diagnostic[];
  partitions: { server: string; warehouse: string }[]; files: string[]; existingModelId: string | null;
  refreshTables: string[]; needsRefresh: boolean;
}
interface Result { modelId: string; reportId: string | null; created: boolean; bound: boolean; refreshed: boolean; warnings: string[] }
interface ModeStatus { enabled: boolean; configured: boolean; reason?: string; signedIn?: boolean }
interface AuthStatus { sp: ModeStatus; device: ModeStatus }
interface Device { userCode: string; verificationUri: string; interval: number }
interface Stage { name: string; state: "pending" | "running" | "done" | "skipped" | "failed"; ms: number | null }
type Job<T> = { stages: Stage[]; elapsedMs: number } & (
  | { state: "running" } | { state: "done"; result: T } | { state: "failed"; error: { code?: string; message: string } }
);
interface Progress { title: string; stages: Stage[]; elapsedMs: number }

/** Polls a plan or publish job until it ends, reporting its stages as they change. */
async function pollJob<T>(jobId: string, onProgress: (job: Job<T>) => void): Promise<T> {
  let transient = 0;
  for (let first = true; ; first = false) {
    await new Promise((r) => setTimeout(r, first ? 500 : 1500));
    let job: Job<T>;
    try {
      job = await api<Job<T>>("/api/jobs/status?id=" + encodeURIComponent(jobId));
      transient = 0;
    } catch (e) {
      if (++transient > 5) throw e;
      continue;
    }
    onProgress(job);
    if (job.state === "done") return job.result;
    if (job.state === "failed") throw new Error((job.error.code ? job.error.code + ": " : "") + job.error.message);
  }
}

const seconds = (ms: number) => (ms / 1000).toFixed(ms < 10_000 ? 1 : 0) + "s";
const MARK: Record<Stage["state"], string> = { pending: "○", running: "", done: "✓", skipped: "–", failed: "✕" };

function Stages({ progress }: { progress: Progress }) {
  return (
    <div role="status" aria-label={progress.title}>
      <p className="status" style={{ margin: 0 }}><Spinner label={progress.title} />{progress.title}... {seconds(progress.elapsedMs)}</p>
      <ol className="stages">
        {progress.stages.map((s) => (
          <li key={s.name} className={s.state}>
            <span className="mark" aria-hidden="true">{s.state === "running" ? <Spinner label={s.name} /> : MARK[s.state]}</span>
            <span>{s.name}{s.state === "skipped" ? " (skipped)" : ""}</span>
            <span className="ms">{s.ms === null ? "" : seconds(s.ms)}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The storage chosen on the view page; the wizard shows it but does not ask again. */
function StorageSummary({ mode, overridden, href }: { mode: string; overridden: number; href: string }) {
  return (
    <>
      {mode}{overridden > 0 ? ", " + overridden + (overridden === 1 ? " table" : " tables") + " overridden" : ""}{" "}
      <Link className="link" href={href} style={{ fontWeight: 400 }}>Change</Link>
    </>
  );
}

const STEPS = ["Identity", "Workspace", "Options", "Changes", "Publish", "Done"];

function Wizard() {
  const view = useSearchParams().get("fqn") ?? "";
  const [step, setStep] = useState(0);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [connections, setConnections] = useState<Connection[]>([]);
  const [workspace, setWorkspace] = useState("");
  const [modelName, setModelName] = useState("");
  const [respectEdits, setRespectEdits] = useState(false);
  const [keepOrphans, setKeepOrphans] = useState(false);
  const [connectionId, setConnectionId] = useState("");
  const [plan, setPlan] = useState<Plan | null>(null);
  const [planJobId, setPlanJobId] = useState<string | null>(null);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [result, setResult] = useState<Result | null>(null);
  const [device, setDevice] = useState<Device | null>(null);
  const [busy, setBusy] = useState(false);
  const [status, setStatus] = useState<AuthStatus | null>(null);
  const [loadingWorkspaces, setLoadingWorkspaces] = useState(false);
  const [workspaceError, setWorkspaceError] = useState<string | null>(null);
  const cancelled = useRef(false);
  const [error, setError] = useState<string | null>(null);

  const choice = useMemo(() => loadChoice(view), [view]);
  const storageHref = viewHref(view, "storage");
  const overridden = Object.keys(choice.overrides).length;
  const storageBody = { mode: choice.mode, overrides: overridesBody(choice) };

  const run = (fn: () => Promise<void>) => {
    setError(null);
    setBusy(true);
    fn().catch((e: Error) => setError(e.message)).finally(() => setBusy(false));
  };

  const track = <T,>(title: string, jobId: string) =>
    pollJob<T>(jobId, (job) => setProgress({ title, stages: job.stages, elapsedMs: job.elapsedMs }));

  useEffect(() => {
    api<AuthStatus>("/api/auth/status")
      .then((j) => {
        setStatus(j);
        if (j.device.signedIn && !j.sp.configured) setStep(1);
      })
      .catch((e: Error) => setError(e.message));
  }, []);

  useEffect(() => {
    if (step !== 1) return;
    setLoadingWorkspaces(true);
    setWorkspaceError(null);
    api<{ workspaces: Workspace[] }>("/api/fabric/workspaces")
      .then((j) => setWorkspaces(j.workspaces))
      .catch((e: Error) => setWorkspaceError(e.message))
      .finally(() => setLoadingWorkspaces(false));
  }, [step]);

  const signIn = () => run(async () => {
    cancelled.current = false;
    const d = await api<Device>("/api/auth/device", {});
    setDevice(d);
    try {
      for (let i = 0; i < 120 && !cancelled.current; i++) {
        const p = await api<{ status: string }>("/api/auth/device/poll", {});
        if (cancelled.current) return;
        if (p.status === "done") { setStep(1); return; }
        await new Promise((r) => setTimeout(r, Math.max(d.interval, 1) * 1000));
      }
      if (!cancelled.current) throw new Error("Sign-in timed out.");
    } finally {
      setDevice(null);
    }
  });

  const cancelSignIn = () => { cancelled.current = true; setDevice(null); setBusy(false); };

  const backToIdentity = () => { setWorkspaceError(null); setError(null); setStep(0); };
  const goBack = () => { setError(null); setStep((s) => Math.max(0, s - 1)); };
  const copyCode = () => { if (device) void navigator.clipboard?.writeText(device.userCode); };

  const doPlan = () => run(async () => {
    setProgress(null);
    const lists = api<{ connections: Connection[] }>("/api/fabric/connections");
    lists.catch(() => undefined);
    try {
      const { jobId } = await api<{ jobId: string }>("/api/publish/plan", { view, workspace, modelName, ...storageBody, respectEdits, keepOrphans });
      const planned = await track<Plan>("Planning publish", jobId);
      setConnections((await lists).connections);
      setPlan(planned);
      setPlanJobId(jobId);
      setStep(3);
    } finally {
      setProgress(null);
    }
  });

  const doApply = () => run(async () => {
    if (!plan) return;
    setProgress(null);
    try {
      const { jobId } = await api<{ jobId: string }>("/api/publish/apply", {
        view, workspace, modelName, ...storageBody, respectEdits, keepOrphans, refresh: plan.needsRefresh,
        connectionId: connectionId || undefined, planJobId,
      });
      setResult(await track<Result>("Publishing", jobId));
      setStep(5);
    } finally {
      setProgress(null);
    }
  });

  const parts = view.split(".");
  const crumbs = [
    { label: "Home", href: "/" },
    ...parts.map((p, i) => ({ label: p, mono: true, href: i === parts.length - 1 ? viewHref(view, "deliver") : undefined })),
  ];
  const sevCls = (sev: string) => "chip " + sev.toLowerCase();

  const back: FooterAction | undefined =
    step === 0 ? { label: "Back", href: viewHref(view, "deliver") }
      : step === 5 ? undefined
        : { label: "Back", onClick: step === 1 ? backToIdentity : goBack, disabled: busy };
  const next: FooterAction | undefined =
    step === 1 ? { label: "Next", disabled: !workspace || busy, onClick: () => setStep(2) }
      : step === 2 ? { label: "Plan publish", busy, onClick: doPlan }
        : step === 3 && plan ? { label: "Continue", disabled: plan.aborted, onClick: () => setStep(4) }
          : step === 4 ? { label: "Publish", busy, onClick: doApply }
            : undefined;

  return (
    <div className={"page" + (step === 5 ? "" : " has-footer")}>
      <PageHeader title="Publish to Fabric" crumbs={crumbs} subtitle={<span className="mono">{view}</span>} />
      <Stepper steps={journeySteps(view)} current={4} label="Journey" />
      <Stepper steps={STEPS.map((s) => ({ id: s, label: s }))} current={step} label="Publish steps" compact />
      {error && <p className="error" role="alert">{error}</p>}

      {step === 0 && (
        <section aria-label="Identity">
          <h2>Who should publish?</h2>
          <p className="muted">Publish as the app&apos;s service principal, or sign in with your own Microsoft account.</p>
          {!status && <p className="status" role="status"><Spinner label="Checking sign-in options" />Checking sign-in options...</p>}
          {status && !status.sp.configured && !status.device.configured && (
            <p className="callout warn" role="alert">
              Publishing to Fabric is not set up for this app yet. {status.sp.reason ?? status.device.reason}
            </p>
          )}
          {status && (
            <div className="choice-grid">
              <InfoTip tip="publish.sp">
              <button className="choice" disabled={busy || !status.sp.configured} aria-busy={busy} aria-describedby="sp-desc" onClick={() => setStep(1)}>
                <img src="/brand/icons/azure-app-registrations.png" alt="" width={44} height={44} />
                <span className="choice-title">Use service principal</span>
                <span id="sp-desc" className="choice-desc">Publish with the app registration configured by your admin. No sign-in needed.</span>
              </button>
              </InfoTip>
              <InfoTip tip="publish.device">
              <button className="choice" disabled={busy || !status.device.configured} aria-busy={busy} aria-describedby="dev-desc" onClick={signIn}>
                <img src="/brand/icons/azure-entra-managed-identities.png" alt="" width={44} height={44} />
                <span className="choice-title">Sign in with Microsoft</span>
                <span id="dev-desc" className="choice-desc">Use your own Entra ID account with a one-time device code.</span>
              </button>
              </InfoTip>
            </div>
          )}
          {status && !status.sp.configured && status.sp.reason && <p className="muted">Service principal unavailable: {status.sp.reason}</p>}
          {status && !status.device.configured && status.device.reason && <p className="muted">Microsoft sign-in unavailable: {status.device.reason}</p>}
          {device && (
            <div className="callout" role="status" style={{ flexDirection: "column", marginTop: "var(--s-5)" }}>
              <p style={{ margin: 0 }}>Go to <a href={device.verificationUri} target="_blank" rel="noreferrer">{device.verificationUri}</a> and enter this code:</p>
              <div className="code-box">
                <span className="code">{device.userCode}</span>
                <button className="ghost" onClick={copyCode}>Copy code</button>
              </div>
              <p className="status" style={{ margin: 0 }}><Spinner label="Waiting for sign-in" />Waiting for sign-in... <button className="link" onClick={cancelSignIn}>Cancel</button></p>
            </div>
          )}
          {busy && !device && <p className="status" role="status"><Spinner label="Starting sign-in" />Starting sign-in...</p>}
        </section>
      )}

      {step === 1 && (
        <section aria-label="Where to publish">
          <h2>Where should it go?</h2>
          <div className="stack" style={{ maxWidth: 520 }}>
            <div className="field">
              <TipLabel htmlFor="pub-ws" tip="publish.workspace">Workspace</TipLabel>
                <select id="pub-ws" value={workspace} disabled={loadingWorkspaces} onChange={(e) => setWorkspace(e.target.value)}>
                  <option value="">{loadingWorkspaces ? "Loading workspaces..." : "Select..."}</option>
                  {workspaces.map((w) => <option key={w.id}>{w.name}</option>)}
                </select>
              {loadingWorkspaces && <Spinner label="Fetching from Fabric" />}
              <span className="help">Only workspaces with Fabric capacity are listed.</span>
            </div>
            <div className="field">
              <TipLabel htmlFor="pub-name" tip="publish.modelName">Model name</TipLabel>
              <input id="pub-name" value={modelName} placeholder="(view name)" onChange={(e) => setModelName(e.target.value)} />
              <span className="help">Leave blank to use the semantic view name.</span>
            </div>
            <div className="field">
              <TipLabel tip="publish.storageMode" id="pub-storage-label">Storage</TipLabel>
              <span aria-labelledby="pub-storage-label" data-testid="storage-summary"><StorageSummary mode={choice.mode} overridden={overridden} href={storageHref} /></span>
            </div>
          </div>
          {workspaceError && (
            <p className="error" role="alert">{workspaceError} <button className="link" onClick={backToIdentity}>Back to identity</button></p>
          )}
          {!loadingWorkspaces && !workspaceError && workspaces.length === 0 && <p className="muted">No workspaces with Fabric capacity are available to this identity.</p>}
        </section>
      )}

      {step === 2 && (
        <section aria-label="Options">
          <h2>Publish options</h2>
          <div className="stack" style={{ maxWidth: 620 }}>
            <InfoTip tip="publish.respectEdits">
              <label className="check-card">
                <input type="checkbox" checked={respectEdits} onChange={(e) => setRespectEdits(e.target.checked)} />
                <strong>Stop on conflicting service-side edits</strong>
              </label>
            </InfoTip>
            <InfoTip tip="publish.keepOrphans">
              <label className="check-card">
                <input type="checkbox" checked={keepOrphans} onChange={(e) => setKeepOrphans(e.target.checked)} />
                <strong>Keep objects no longer in the view</strong>
              </label>
            </InfoTip>
          </div>
          {progress && <Stages progress={progress} />}
        </section>
      )}

      {step === 3 && plan && (
        <section aria-label="Changes">
          <h2 style={{ marginBottom: "var(--s-4)" }}>{plan.created ? "Create" : "Update"} {plan.name} <span className={"chip " + (plan.created ? "ok" : "info")}>{plan.created ? "New" : "Existing"}</span></h2>
          {plan.aborted && <p className="callout err">The plan was aborted; resolve the errors below and plan again.</p>}
          {plan.diagnostics.length > 0 && (
            <div className="table-wrap">
              <table><tbody>
                {plan.diagnostics.map((d, i) => (
                  <tr key={i}><td className="mono">{d.code}</td><td><span className={sevCls(d.severity)}>{d.severity}</span></td><td>{d.subject}</td><td>{d.message}</td></tr>
                ))}
              </tbody></table>
            </div>
          )}
          <p>{plan.files.length} files will be sent.</p>
        </section>
      )}

      {step === 4 && plan && (
        <section aria-label="Publish">
          <h2>Ready to publish</h2>
          <div className="card" style={{ marginBottom: "var(--s-5)" }}>
            <dl className="summary">
              <dt>View</dt><dd className="mono">{view}</dd>
              <dt>Workspace</dt><dd>{workspace}</dd>
              <dt>Model</dt><dd>{plan.name} ({plan.created ? "new" : "update"})</dd>
              <dt>Storage</dt><dd><StorageSummary mode={choice.mode} overridden={overridden} href={storageHref} /></dd>
            </dl>
          </div>
          {plan.partitions.length === 1 ? (
            <div className="field" style={{ maxWidth: 520 }}>
              <TipLabel htmlFor="pub-conn" tip="publish.connection">Snowflake connection</TipLabel>
                <select id="pub-conn" value={connectionId} onChange={(e) => setConnectionId(e.target.value)}>
                  <option value="">Match {plan.partitions[0]!.server} automatically</option>
                  {connections.map((c) => <option key={c.id} value={c.id}>{c.name} ({c.path})</option>)}
                </select>
            </div>
          ) : (
            <p className="error">PBIGEN134: the model uses {plan.partitions.length} Snowflake sources, so it cannot be bound automatically.</p>
          )}
          {plan.needsRefresh && (
            <p className="muted">
              <TipLabel tip="publish.refresh">Will refresh after binding</TipLabel>:{" "}
              {plan.refreshTables.length === 1 && plan.refreshTables[0] === "(all tables)"
                ? "the model uses Import or Dual"
                : plan.refreshTables.length + (plan.refreshTables.length === 1 ? " table uses" : " tables use") + " Import or Dual"}.
            </p>
          )}
          {progress && <Stages progress={progress} />}
        </section>
      )}

      {step === 5 && result && (
        <section className="done" aria-label="Done">
          <img className="done-icon" src="/brand/icons/check.png" alt="" />
          <h2>Published</h2>
          <ul>
            <li>Semantic model {result.created ? "created" : "updated"}: {result.modelId}</li>
            <li>Report: {result.reportId ?? "not published"}</li>
            <li>Bound: {String(result.bound)}; refreshed: {String(result.refreshed)}</li>
          </ul>
          {result.warnings.map((w) => <p key={w} className="warning">{w}</p>)}
          <div className="actions">
            <Link className="btn primary" href="/history">View publish history</Link>
            <Link className="btn" href={viewHref(view, "deliver")}>Back to semantic view</Link>
            <button onClick={() => { setResult(null); setPlan(null); setPlanJobId(null); setStep(1); }}>Publish again</button>
          </div>
        </section>
      )}

      {step !== 5 && <WizardFooter back={back} next={next} />}
    </div>
  );
}

export default function PublishPage() {
  return <Suspense fallback={<Pending>Loading publish wizard...</Pending>}><Wizard /></Suspense>;
}
