// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { TABLE_MODES, type TableMode } from "@/lib/overlay";
import InfoTip from "./InfoTip";

export interface TableRow { name: string; mode: string }

interface Props {
  tables: TableRow[];
  overrides: Record<string, TableMode>;
  allowLimited: boolean;
  onOverride: (table: string, mode: TableMode | null) => void;
  onAllowLimited: (value: boolean) => void;
}

const LABEL: Record<TableMode, string> = { import: "Import", directQuery: "DirectQuery", dual: "Dual" };

export default function StorageGrid({ tables, overrides, allowLimited, onOverride, onAllowLimited }: Props) {
  const effective = tables.map((t) => overrides[t.name] ?? t.mode);
  const mixed = effective.includes("import") && effective.includes("directQuery");
  return (
    <section aria-label="Per-table storage">
      <p className="muted" style={{ marginTop: 0 }}>
        The model-wide preset fills each table. Change a table to override it. Import and DirectQuery tables that share a
        relationship need Dual in between, or limited relationships.
      </p>
      <div className="table-wrap"><table className="grid">
        <thead><tr><th>Table</th><th><InfoTip tip="view.tableMode">Storage mode</InfoTip></th><th /></tr></thead>
        <tbody>
          {tables.map((t) => {
            const overridden = t.name in overrides;
            return (
              <tr key={t.name}>
                <td className="mono">{t.name}</td>
                <td>
                  <select
                    aria-label={"Storage mode for " + t.name}
                    value={overrides[t.name] ?? t.mode}
                    onChange={(e) => onOverride(t.name, e.target.value as TableMode)}
                  >
                    {TABLE_MODES.map((m) => <option key={m} value={m}>{LABEL[m]}</option>)}
                  </select>
                </td>
                <td>
                  {overridden && <span className="chip">override</span>}{" "}
                  {overridden && <button className="link" onClick={() => onOverride(t.name, null)}>Reset</button>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table></div>
      {mixed && (
        <div className="callout warn" style={{ marginTop: "var(--s-4)" }}><div>
          This mixes Import and DirectQuery tables. If they are related, Power BI treats the relationship as limited and the
          preview fails with PBIGEN085 unless you make one side Dual or allow it.{" "}
          <InfoTip tip="view.limitedRel"><label><input type="checkbox" checked={allowLimited} onChange={(e) => onAllowLimited(e.target.checked)} /> Allow limited relationships</label></InfoTip>
        </div></div>
      )}
    </section>
  );
}
