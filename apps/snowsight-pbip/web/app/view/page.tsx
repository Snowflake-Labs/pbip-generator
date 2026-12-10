// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Suspense, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import PageHeader from "@/components/PageHeader";
import Spinner, { Pending } from "@/components/Spinner";
import Stepper from "@/components/Stepper";
import WizardFooter, { type FooterAction } from "@/components/WizardFooter";
import type { TableMode } from "@/lib/overlay";
import { DEFAULT_CHOICE, loadChoice, overridesBody, saveChoice, type StorageChoice } from "@/lib/storageState";
import { api } from "@/lib/api";
import { pushRecent } from "@/lib/recent";
import { VIEW_STEPS, STEP_LABEL, journeySteps, parseStep, viewHref, type ViewStep } from "@/lib/journey";
import { severityCounts, type Preview, type StepCtx } from "./types";
import ModelStep from "./steps/ModelStep";
import StorageStep from "./steps/StorageStep";
import ReviewStep from "./steps/ReviewStep";
import DeliverStep from "./steps/DeliverStep";

// A preview is a stored-procedure call, so one per view and storage choice is kept for the browser session.
const previewKey = (fqn: string, c: StorageChoice) => "pbipgen.preview:" + fqn + ":" + c.mode + ":" + JSON.stringify(overridesBody(c) ?? null);

function cachedPreview(key: string): Preview | null {
  try {
    const raw = window.sessionStorage.getItem(key);
    return raw ? (JSON.parse(raw) as Preview) : null;
  } catch {
    return null;
  }
}

function storePreview(key: string, preview: Preview): void {
  try {
    window.sessionStorage.setItem(key, JSON.stringify(preview));
  } catch {
    /* storage full or unavailable: the next visit just previews again */
  }
}

/** How long override clicks settle before a preview is requested. */
const OVERRIDE_DEBOUNCE_MS = 250;

function Detail() {
  const params = useSearchParams();
  const fqn = params.get("fqn") ?? "";
  const step = parseStep(params.get("step"));
  const [choice, setChoice] = useState(DEFAULT_CHOICE);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);
  const inflight = useRef<AbortController | null>(null);
  const debounce = useRef<ReturnType<typeof setTimeout> | null>(null);

  const body = (c = choice) => ({ view: fqn, mode: c.mode, overrides: overridesBody(c) });
  // A newer preview cancels the one in flight. `force` skips the session cache (Refresh preview).
  const doPreview = (c = choice, force = false) => {
    inflight.current?.abort();
    inflight.current = null;
    setError(null);
    const key = previewKey(fqn, c);
    const hit = force ? null : cachedPreview(key);
    if (hit) {
      setPreview(hit);
      setLoading(false);
      return;
    }
    const controller = new AbortController();
    inflight.current = controller;
    setLoading(true);
    api<Preview>("/api/preview", body(c), controller.signal).then(
      (result) => {
        storePreview(key, result);
        if (inflight.current === controller) setPreview(result);
      },
      (e: Error) => {
        if (inflight.current === controller && !controller.signal.aborted) setError(e.message);
      },
    ).finally(() => {
      if (inflight.current === controller) {
        inflight.current = null;
        setLoading(false);
      }
    });
  };

  const doExport = async () => {
    setError(null);
    setExporting(true);
    try {
      const { url } = await api<{ url: string }>("/api/export", body());
      window.location.assign(url);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setExporting(false);
    }
  };

  useEffect(() => {
    setPreview(null);
    const c = loadChoice(fqn);
    setChoice(c);
    if (fqn) { pushRecent(fqn); doPreview(c); }
    return () => {
      inflight.current?.abort();
      if (debounce.current) clearTimeout(debounce.current);
    };
  }, [fqn]);

  const update = (next: StorageChoice, settle = 0) => {
    setChoice(next);
    saveChoice(fqn, next);
    if (debounce.current) clearTimeout(debounce.current);
    debounce.current = null;
    if (settle === 0) return doPreview(next);
    debounce.current = setTimeout(() => { debounce.current = null; doPreview(next); }, settle);
  };

  const onOverride = (t: string, m: TableMode | null) => {
    const overrides = { ...choice.overrides };
    if (m === null) delete overrides[t];
    else overrides[t] = m;
    update({ ...choice, overrides }, OVERRIDE_DEBOUNCE_MS);
  };

  const parts = fqn.split(".");
  const crumbs = [
    { label: "Home", href: "/" },
    ...parts.map((p) => ({ label: p, mono: true })),
  ];

  const idx = VIEW_STEPS.indexOf(step);
  const go = (s: ViewStep) => viewHref(fqn, s);
  const back: FooterAction = idx === 0 ? { label: "Back to Home", href: "/" } : { label: "Back", href: go(VIEW_STEPS[idx - 1]!) };
  const next: FooterAction | undefined = idx < VIEW_STEPS.length - 1
    ? { label: "Next: " + STEP_LABEL[VIEW_STEPS[idx + 1]!], href: go(VIEW_STEPS[idx + 1]!), disabled: !preview }
    : undefined;

  const counts = useMemo(() => severityCounts(preview?.diagnostics ?? []), [preview]);
  const errors = counts.ERROR ?? 0;
  const warnings = counts.WARNING ?? 0;
  const status = loading
    ? <span className="status"><Spinner label="Refreshing preview" />Refreshing preview...</span>
    : preview
      ? [
        `${preview.tables?.length ?? 0} tables`,
        `${preview.relationships?.length ?? 0} relationships`,
        errors ? `${errors} errors` : null,
        warnings ? `${warnings} warnings` : null,
        `${Object.keys(preview.files).length} files`,
      ].filter(Boolean).join(" · ")
      : null;

  const ctx: StepCtx | null = preview ? { fqn, choice, preview, exporting, update, onOverride, doExport } : null;

  return (
    <div className="page has-footer">
      <PageHeader
        title={<>
          <img src="/brand/view.png" alt="" width={28} height={26} /> {parts[parts.length - 1] || "Semantic view"}
        </>}
        crumbs={crumbs}
        actions={<>
          {fqn && <Link className="btn outline" href={"/sync?fqn=" + encodeURIComponent(fqn)}>Sync this view</Link>}
          <button className="ghost" disabled={loading || !fqn} aria-busy={loading} onClick={() => doPreview(choice, true)}>
            <img src="/brand/icons/refresh.png" alt="" width={16} height={16} />Refresh preview
          </button>
        </>}
      />
      <Stepper steps={journeySteps(fqn)} current={1 + idx} label="Journey" replace />
      {error && <p className="error" role="alert">{error}</p>}
      {!ctx && loading && <Pending>Loading preview...</Pending>}
      {ctx && (
        <div className={loading ? "refreshing" : undefined} aria-busy={loading}>
          {step === "model" && <ModelStep ctx={ctx} />}
          {step === "storage" && <StorageStep ctx={ctx} />}
          {step === "review" && <ReviewStep ctx={ctx} />}
          {step === "deliver" && <DeliverStep ctx={ctx} />}
        </div>
      )}
      <WizardFooter back={back} next={next} status={status} />
    </div>
  );
}

export default function ViewPage() {
  return <Suspense fallback={<Pending>Loading semantic view...</Pending>}><Detail /></Suspense>;
}
