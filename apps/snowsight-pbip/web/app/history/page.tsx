// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useRef, useState } from "react";
import { TTL, useCached } from "@/lib/useCached";
import Spinner, { Pending } from "@/components/Spinner";
import PageHeader from "@/components/PageHeader";
import EmptyState from "@/components/EmptyState";
import { relativeTime } from "@/lib/time";

interface Row { workspace: string; item: string; type: string; version: number; publishedAt: string; publishedBy: string }

const linkKey = (r: Row) => r.workspace + "/" + r.item + "/" + r.type;

function queryFor(workspace: string, publishedBy: string): string {
  const q = new URLSearchParams();
  if (workspace) q.set("workspace", workspace);
  if (publishedBy) q.set("publishedBy", publishedBy);
  return q.toString();
}

export default function History() {
  const [workspace, setWorkspace] = useState("");
  const [publishedBy, setPublishedBy] = useState("");
  // The filters actually queried: typing is debounced, but clearing both (and the first load) is not.
  const [query, setQuery] = useState("");
  useEffect(() => {
    const next = queryFor(workspace, publishedBy);
    if (!next) {
      setQuery("");
      return;
    }
    const timer = setTimeout(() => setQuery(next), 300);
    return () => clearTimeout(timer);
  }, [workspace, publishedBy]);

  // Rows come straight from Snowflake; the Fabric links follow and upgrade item names when they arrive.
  const listed = useCached<{ records: Row[] }>("/api/history?" + query, TTL.live);
  const linked = useCached<{ links: Record<string, string> }>(listed.data ? "/api/history/links?" + query : null, TTL.list);

  // While a new filter loads, keep showing the last rows rather than blanking the table.
  const shown = useRef<Row[] | null>(null);
  if (listed.data) shown.current = listed.data.records;
  const rows = listed.data?.records ?? shown.current;
  const loading = !listed.data && !listed.error;
  const links = linked.data?.links ?? {};

  return (
    <div className="page">
      <PageHeader title="Publish history" crumbs={[{ label: "Home", href: "/" }, { label: "History" }]} />
      <div className="filter-bar">
        <label>Workspace <input value={workspace} onChange={(e) => setWorkspace(e.target.value)} /></label>
        <label>Published by <input value={publishedBy} onChange={(e) => setPublishedBy(e.target.value)} /></label>
      </div>
      {listed.error && <p className="error" role="alert">{listed.error}</p>}
      {loading && !rows && <Pending>Loading history...</Pending>}
      {loading && rows && <p className="status" role="status"><Spinner label="Refreshing history" />Refreshing...</p>}
      {rows && rows.length === 0 && !loading && <EmptyState icon="launch" title="No publish records found">Adjust the filters, or publish a semantic view to Fabric.</EmptyState>}
      {rows && rows.length > 0 && (
        <div className="table-wrap">
          <table className={loading ? "refreshing" : undefined}>
            <thead><tr><th>Workspace</th><th>Item</th><th>Type</th><th>Version</th><th>When</th><th>By</th></tr></thead>
            <tbody>{rows.map((r, i) => {
              const url = links[linkKey(r)];
              return (
                <tr key={i}><td>{r.workspace}</td><td>{url ? <a href={url} target="_blank" rel="noopener noreferrer">{r.item}</a> : r.item}</td><td><span className="chip">{r.type}</span></td><td>{r.version}</td><td title={r.publishedAt}>{relativeTime(r.publishedAt)}</td><td className="mono">{r.publishedBy}</td></tr>
              );
            })}</tbody>
          </table>
        </div>
      )}
    </div>
  );
}
