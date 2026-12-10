// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import ModelDiagram from "@/components/ModelDiagram";
import EmptyState from "@/components/EmptyState";
import InfoTip from "@/components/InfoTip";
import type { StepCtx } from "../types";

const MODES: [string, string][] = [["import", "Import"], ["directQuery", "DirectQuery"], ["dual", "Dual"], ["composite", "Composite"]];

export default function ModelStep({ ctx }: { ctx: StepCtx }) {
  const { preview, choice, update, onOverride } = ctx;
  const hasDiagram = !!preview.tables?.length && preview.tables.some((t) => t.columns);
  const overrides = Object.keys(choice.overrides).length;
  return (
    <section aria-label="Model">
      <div className="row" style={{ justifyContent: "space-between", marginBottom: "var(--s-4)" }}>
        <div className="stat-pills" style={{ margin: 0 }}>
          <div className="stat"><span className="n">{preview.tables?.length ?? 0}</span><span className="l"><InfoTip tip="view.tables">Tables</InfoTip></span></div>
          <div className="stat"><span className="n">{preview.relationships?.length ?? 0}</span><span className="l"><InfoTip tip="view.relationships">Relationships</InfoTip></span></div>
          <div className="stat"><span className="n">{overrides}</span><span className="l"><InfoTip tip="view.overrides">Overrides</InfoTip></span></div>
        </div>
        <div className="field" style={{ margin: 0, flexDirection: "row", alignItems: "center", gap: "var(--s-2)" }}>
          <InfoTip tip="view.storageMode"><label htmlFor="model-mode" className="field-label">Storage mode</label></InfoTip>
          <select id="model-mode" value={choice.mode} onChange={(e) => update({ ...choice, mode: e.target.value, overrides: {} })}>
            {MODES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </div>
      </div>
      <div className="card" style={{ padding: "var(--s-4)" }}>
        {hasDiagram ? (
          <ModelDiagram tables={preview.tables ?? []} relationships={preview.relationships ?? []} overrides={choice.overrides} onOverride={onOverride} />
        ) : (
          <EmptyState icon="cube" title={preview.tables?.length ? "No diagram yet" : "No tables"}>
            {preview.tables?.length
              ? "The deployed procedures do not return columns or relationships yet. Reinstall them (tools/deploy_sproc.py) to see the model diagram."
              : "This view has no tables to draw."}
          </EmptyState>
        )}
      </div>
    </section>
  );
}
