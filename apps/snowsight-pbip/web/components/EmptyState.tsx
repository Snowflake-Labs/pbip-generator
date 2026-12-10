// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import type { ReactNode } from "react";

export default function EmptyState({ icon, title, children }: { icon: string; title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <img src={`/brand/icons/${icon}.png`} alt="" width={56} height={56} />
      <h3>{title}</h3>
      {children && <p style={{ margin: 0, maxWidth: "46ch" }}>{children}</p>}
    </div>
  );
}
