// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import type { ModelRelationship, ModelTable } from "@/lib/modelLayout";
import type { TableMode } from "@/lib/overlay";
import type { StorageChoice } from "@/lib/storageState";

export interface Diagnostic { code: string; severity: string; subject: string; message: string }
export interface Preview {
  name: string; files: Record<string, number>; diagnostics: Diagnostic[];
  tables?: ModelTable[]; relationships?: ModelRelationship[];
}

export interface StepCtx {
  fqn: string;
  choice: StorageChoice;
  preview: Preview;
  exporting: boolean;
  update: (next: StorageChoice) => void;
  onOverride: (table: string, mode: TableMode | null) => void;
  doExport: () => void;
}

/** Diagnostics per upper-cased severity. */
export function severityCounts(diagnostics: Diagnostic[]): Record<string, number> {
  const out: Record<string, number> = {};
  for (const d of diagnostics) {
    const s = d.severity.toUpperCase();
    out[s] = (out[s] ?? 0) + 1;
  }
  return out;
}
