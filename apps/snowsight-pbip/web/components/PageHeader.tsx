// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
import Link from "next/link";
import type { ReactNode } from "react";

export type Crumb = { label: string; href?: string; mono?: boolean };

export default function PageHeader({ title, crumbs, actions, subtitle }: { title: ReactNode; crumbs?: Crumb[]; actions?: ReactNode; subtitle?: ReactNode }) {
  return (
    <header className="page-header">
      <div className="titles">
        {crumbs && crumbs.length > 0 && (
          <nav aria-label="Breadcrumb">
            <ol className="breadcrumb">
              {crumbs.map((c) => (
                <li key={c.label} className={c.mono ? "mono" : undefined}>
                  {c.href ? <Link href={c.href}>{c.label}</Link> : c.label}
                </li>
              ))}
            </ol>
          </nav>
        )}
        <h1>{title}</h1>
        {subtitle && <p className="muted" style={{ margin: "var(--s-2) 0 0" }}>{subtitle}</p>}
      </div>
      {actions && <div className="actions">{actions}</div>}
    </header>
  );
}
