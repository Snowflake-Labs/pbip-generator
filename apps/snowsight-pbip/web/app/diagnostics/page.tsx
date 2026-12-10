// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useState } from "react";
import { TTL, useCached } from "@/lib/useCached";
import Spinner, { Pending } from "@/components/Spinner";
import PageHeader from "@/components/PageHeader";

interface Check { id: string; label: string; status: "ok" | "warn" | "fail" | "skip"; detail: string; fix?: string }

const CHIP: Record<Check["status"], string> = { ok: "chip ok", warn: "chip warning", fail: "chip error", skip: "chip" };

export default function Diagnostics() {
  // Results from the last 15s are shown at once; "Run again" re-runs the checks and keeps the old ones on screen.
  const health = useCached<{ checks: Check[] }>("/api/health", TTL.live);
  const [rerunning, setRerunning] = useState(false);
  const checks = health.data?.checks ?? null;
  const rerun = () => {
    setRerunning(true);
    void health.reload().finally(() => setRerunning(false));
  };

  return (
    <div className="page">
      <PageHeader
        title="Diagnostics"
        crumbs={[{ label: "Home", href: "/" }, { label: "Diagnostics" }]}
        actions={<button type="button" disabled={!checks || rerunning} onClick={rerun}>Run again</button>}
      />
      {health.error && <p className="error" role="alert">{health.error}</p>}
      {!checks && !health.error && <Pending>Running checks...</Pending>}
      {rerunning && <p className="status" role="status"><Spinner label="Running checks" />Running checks again...</p>}
      {checks && (
        <div className="table-wrap">
          <table className={rerunning ? "refreshing" : undefined}>
            <thead><tr><th>Check</th><th>Status</th><th>Detail</th></tr></thead>
            <tbody>{checks.map((c) => (
              <tr key={c.id}>
                <td>{c.label}</td>
                <td><span className={CHIP[c.status]}>{c.status}</span></td>
                <td>{c.detail}{c.fix && <><br /><strong>Fix:</strong> {c.fix}</>}</td>
              </tr>
            ))}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}
