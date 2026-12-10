// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link, { useLinkStatus } from "next/link";
import Spinner from "@/components/Spinner";
import { useSearchParams } from "next/navigation";
import { Suspense, useEffect, useMemo, useState, type KeyboardEvent } from "react";
import { buildTree, countViews, filterViews, type ViewRef } from "@/lib/tree";
import { TTL, useCached } from "@/lib/useCached";

const EXPANDED_KEY = "pbip:expanded";

function loadExpanded(): Set<string> {
  try {
    return new Set(JSON.parse(window.sessionStorage.getItem(EXPANDED_KEY) ?? "[]") as string[]);
  } catch {
    return new Set();
  }
}

function NavPending() {
  const { pending } = useLinkStatus();
  return pending ? <Spinner label="Opening semantic view" /> : null;
}

function Tree() {
  const selected = useSearchParams().get("fqn") ?? "";
  const loaded = useCached<{ views: ViewRef[] }>("/api/views", TTL.list);
  const views = loaded.data?.views ?? null;
  const error = views ? null : loaded.error;
  const [query, setQuery] = useState("");
  const [expanded, setExpanded] = useState<Set<string>>(new Set());

  useEffect(() => {
    setExpanded(loadExpanded());
  }, []);

  const searching = query.trim() !== "";
  const tree = useMemo(() => buildTree(filterViews(views ?? [], query)), [views, query]);

  const isOpen = (id: string, containsSelected: boolean) => searching || expanded.has(id) || containsSelected;
  const toggle = (id: string) => {
    const next = new Set(expanded);
    if (next.has(id)) next.delete(id);
    else next.add(id);
    setExpanded(next);
    try {
      window.sessionStorage.setItem(EXPANDED_KEY, JSON.stringify([...next]));
    } catch {
      /* ignore */
    }
  };

  const onKeyDown = (e: KeyboardEvent<HTMLElement>) => {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    const items = [...e.currentTarget.querySelectorAll<HTMLElement>("[data-treeitem]")];
    const at = items.indexOf(document.activeElement as HTMLElement);
    const next = items[at + (e.key === "ArrowDown" ? 1 : -1)];
    if (next) {
      e.preventDefault();
      next.focus();
    }
  };

  return (
    <nav className="tree-nav" aria-label="Semantic views">
      <input
        type="search"
        className="search"
        placeholder="Search semantic views"
        aria-label="Search semantic views"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {error && <p className="error">{error}</p>}
      {!views && !error && <p className="muted"><Spinner label="Loading semantic views" />Loading semantic views...</p>}
      {views && tree.length === 0 && <p className="muted">{searching ? "No matching semantic views." : "No semantic views found."}</p>}
      <ul role="tree" className="tree" onKeyDown={onKeyDown}>
        {tree.map((db) => {
          const dbOpen = isOpen(db.name, selected.startsWith(db.name + "."));
          return (
            <li key={db.name} role="treeitem" aria-expanded={dbOpen}>
              <button data-treeitem className="node" onClick={() => toggle(db.name)}>
                <img src="/brand/database.png" alt="" width={16} height={16} />
                <span className="label">{db.name}</span>
                <span className="count">{countViews(db)}</span>
              </button>
              {dbOpen && (
                <ul role="group">
                  {db.schemas.map((schema) => {
                    const id = db.name + "." + schema.name;
                    const schemaOpen = isOpen(id, selected.startsWith(id + "."));
                    return (
                      <li key={id} role="treeitem" aria-expanded={schemaOpen}>
                        <button data-treeitem className="node" onClick={() => toggle(id)}>
                          <img src="/brand/schema.png" alt="" width={16} height={14} />
                          <span className="label">{schema.name}</span>
                          <span className="count">{schema.views.length}</span>
                        </button>
                        {schemaOpen && (
                          <ul role="group">
                            {schema.views.map((v) => (
                              <li key={v.fqn} role="treeitem" aria-selected={v.fqn === selected}>
                                <Link
                                  data-treeitem
                                  className={"node leaf" + (v.fqn === selected ? " selected" : "")}
                                  href={"/view?fqn=" + encodeURIComponent(v.fqn)}
                                  aria-label={v.fqn}
                                  title={v.fqn}
                                >
                                  <img src="/brand/view.png" alt="" width={16} height={14} />
                                  <span className="label">{v.name}</span>
                                  <NavPending />
                                </Link>
                              </li>
                            ))}
                          </ul>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </li>
          );
        })}
      </ul>
    </nav>
  );
}

export default function Sidebar() {
  return (
    <Suspense fallback={<nav className="tree-nav" />}>
      <Tree />
    </Suspense>
  );
}
