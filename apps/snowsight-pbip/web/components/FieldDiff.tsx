// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from "react";
import InfoTip from "@/components/InfoTip";
import type { TipKey } from "@/lib/helpText";

function cell(side: string, label: string, value: string | null, changed: boolean, tip: TipKey): ReactNode {
  return (
    <div className={"diff-cell " + side + (changed ? " changed" : "")}>
      <InfoTip tip={tip}><span className="diff-label">{label}{changed && <span className="sr-only"> (changed)</span>}</span></InfoTip>
      <pre className="diff-value">{value === null ? <span className="muted">(absent)</span> : value}</pre>
    </div>
  );
}

export interface FieldDiffProps {
  kind: string;
  identity: string;
  attr: string;
  base: string | null;
  sv: string | null;
  pbi: string | null;
  detail?: string;
  tone?: string;
}

/** One field on the three sides of a sync: the last synced value, Snowflake and Power BI. */
export default function FieldDiff({ kind, identity, attr, base, sv, pbi, detail, tone = "info" }: FieldDiffProps) {
  return (
    <div className="field-diff">
      <div className="diff-head">
        <span className={"chip " + tone}>{kind}</span>
        <strong className="mono">{identity}</strong>
        <span className="muted mono">{attr}</span>
      </div>
      <div className="diff-grid">
        {cell("base", "Last synced", base, false, "diff.base")}
        {cell("sv", "Snowflake", sv, sv !== base, "diff.sv")}
        {cell("pbi", "Power BI", pbi, pbi !== base, "diff.pbi")}
      </div>
      {detail && <p className="muted diff-detail">{detail}</p>}
    </div>
  );
}
