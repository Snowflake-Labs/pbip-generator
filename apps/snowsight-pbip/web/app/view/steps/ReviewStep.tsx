// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useMemo, useState } from "react";
import EmptyState from "@/components/EmptyState";
import InfoTip from "@/components/InfoTip";
import { severityCounts, type StepCtx } from "../types";

const ORDER = ["ERROR", "WARNING", "INFO"];

function icon(path: string): string {
  if (/\.(json|pbir|pbism|platform)$/i.test(path)) return "json";
  if (/\.(tmdl|dax|m)$/i.test(path)) return "code";
  return "file";
}

function size(n: number): string {
  return n < 1024 ? `${n} B` : `${(n / 1024).toFixed(1)} KB`;
}

export default function ReviewStep({ ctx }: { ctx: StepCtx }) {
  const { preview } = ctx;
  const [tab, setTab] = useState<"diagnostics" | "files">("diagnostics");
  const sorted = useMemo(
    () => [...preview.diagnostics].sort((x, y) => ORDER.indexOf(x.severity.toUpperCase()) - ORDER.indexOf(y.severity.toUpperCase())),
    [preview.diagnostics],
  );
  const counts = useMemo(() => severityCounts(preview.diagnostics), [preview.diagnostics]);
  const count = (s: string) => counts[s] ?? 0;
  const files = Object.entries(preview.files);
  return (
    <section aria-label="Review">
      <div className="stat-pills">
        <span className="chip error">{count("ERROR")} errors</span>
        <span className="chip warning">{count("WARNING")} warnings</span>
        <span className="chip info">{count("INFO")} notes</span>
      </div>
      <div className="tabs" role="tablist">
        <InfoTip tip="view.diagnostics"><button role="tab" aria-selected={tab === "diagnostics"} onClick={() => setTab("diagnostics")}>{`Diagnostics (${preview.diagnostics.length})`}</button></InfoTip>
        <InfoTip tip="view.files"><button role="tab" aria-selected={tab === "files"} onClick={() => setTab("files")}>Files</button></InfoTip>
      </div>
      <div className="card" role="tabpanel">
        {tab === "diagnostics" && (sorted.length ? (
          <div className="table-wrap" style={{ boxShadow: "none" }}>
            <table>
              <thead><tr><th>Code</th><th>Severity</th><th>Subject</th><th>Message</th></tr></thead>
              <tbody>
                {sorted.map((d, i) => (
                  <tr key={i}>
                    <td className="mono">{d.code}</td>
                    <td><span className={"chip " + d.severity.toLowerCase()}>{d.severity}</span></td>
                    <td className="mono">{d.subject}</td>
                    <td>{d.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <EmptyState icon="check" title="No diagnostics">Nothing to flag for this model.</EmptyState>
        ))}
        {tab === "files" && (
          <ul className="file-list">
            {files.map(([p, n]) => (
              <li key={p}>
                <img src={`/brand/icons/${icon(p)}.png`} alt="" width={20} height={20} />
                <span className="mono">{p}</span>
                <span className="size">{size(n)}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </section>
  );
}
