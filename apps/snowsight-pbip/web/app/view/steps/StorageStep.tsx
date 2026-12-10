// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import EmptyState from "@/components/EmptyState";
import StorageGrid from "@/components/StorageGrid";
import type { StepCtx } from "../types";

export default function StorageStep({ ctx }: { ctx: StepCtx }) {
  const { preview, choice, update, onOverride } = ctx;
  return (
    <div className="card">
      {preview.tables?.length ? (
        <StorageGrid
          tables={preview.tables}
          overrides={choice.overrides}
          allowLimited={choice.allowLimited}
          onOverride={onOverride}
          onAllowLimited={(v) => update({ ...choice, allowLimited: v })}
        />
      ) : (
        <EmptyState icon="table" title="No tables reported">No tables reported for this view.</EmptyState>
      )}
    </div>
  );
}
