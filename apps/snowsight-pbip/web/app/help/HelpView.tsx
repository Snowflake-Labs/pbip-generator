// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useEffect, useMemo, useState } from "react";
import type { ReactNode } from "react";
import EmptyState from "@/components/EmptyState";
import { SyncStatus } from "@/components/SyncBits";
import { HELP_GROUPS, HELP_SECTIONS, STATUS_GLOSSARY, STORAGE_GLOSSARY, TERM_GLOSSARY } from "@/lib/helpText";
import type { HelpBlock, HelpSection } from "@/lib/helpText";

const GLOSSARIES: Record<"statuses" | "storage" | "terms", [string, string][]> = {
  statuses: Object.entries(STATUS_GLOSSARY),
  storage: STORAGE_GLOSSARY,
  terms: TERM_GLOSSARY,
};

/** Wraps each case-insensitive match of `q` in <mark>. */
function mark(text: string, q: string): ReactNode {
  if (!q) return text;
  const re = new RegExp("(" + q.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + ")", "gi");
  return text.split(re).map((part, i) => (i % 2 ? <mark key={i}>{part}</mark> : part));
}

/** Renders `code` and [label](#id) links, highlighting matches of `q`. */
function inline(text: string, q: string): ReactNode[] {
  return text.split(/(`[^`]+`|\[[^\]]+\]\(#[^)]+\))/).map((part, i) => {
    if (part.startsWith("`") && part.endsWith("`") && part.length > 1) return <code key={i}>{mark(part.slice(1, -1), q)}</code>;
    const link = /^\[([^\]]+)\]\(#([^)]+)\)$/.exec(part);
    if (link) return <a key={i} href={"#" + link[2]}>{mark(link[1] ?? "", q)}</a>;
    return <span key={i}>{mark(part, q)}</span>;
  });
}

function blockText(b: HelpBlock): string[] {
  if ("p" in b) return [b.p];
  if ("list" in b) return b.list;
  if ("terms" in b) return b.terms.flat();
  if ("callout" in b) return [b.callout];
  return GLOSSARIES[b.glossary].flat();
}

const hit = (q: string) => (s: string) => s.toLowerCase().includes(q);

/** Narrows a section to what matches the search; a title match keeps everything. Null when nothing matches. */
function filter(s: HelpSection, q: string): HelpSection | null {
  if (!q || hit(q)(s.title)) return s;
  const body = s.body.flatMap((b): HelpBlock[] => {
    if ("terms" in b) {
      const terms = b.terms.filter((t) => t.some(hit(q)));
      return terms.length ? [{ terms }] : [];
    }
    return blockText(b).some(hit(q)) ? [b] : [];
  });
  return body.length ? { ...s, body } : null;
}

function Block({ b, q }: { b: HelpBlock; q: string }) {
  if ("p" in b) return <p>{inline(b.p, q)}</p>;
  if ("list" in b) {
    const items = b.list.map((t, i) => <li key={i}>{inline(t, q)}</li>);
    return b.ordered ? <ol>{items}</ol> : <ul>{items}</ul>;
  }
  if ("terms" in b) return <dl className="help-terms">{b.terms.map(([t, d]) => <div key={t}><dt>{inline(t, q)}</dt><dd>{inline(d, q)}</dd></div>)}</dl>;
  if ("callout" in b) return <div className={"callout" + (b.tone === "warn" ? " warn" : "")}><span>{inline(b.callout, q)}</span></div>;
  const rows = GLOSSARIES[b.glossary].filter((r) => !q || r.some(hit(q)));
  if (!rows.length) return null;
  return (
    <dl className={"help-terms" + (b.glossary === "statuses" ? " statuses" : "")}>
      {rows.map(([t, d]) => (
        <div key={t} id={b.glossary === "statuses" ? "status-" + t.toLowerCase() : undefined}>
          <dt>{b.glossary === "statuses" ? <SyncStatus status={t} /> : mark(t, q)}</dt>
          <dd>{inline(d, q)}</dd>
        </div>
      ))}
    </dl>
  );
}

/** Scrolls to the section named in the URL hash and briefly highlights it. */
function useHashFocus() {
  useEffect(() => {
    const go = () => {
      const id = decodeURIComponent(location.hash.slice(1));
      const el = id ? document.getElementById(id) : null;
      if (!el) return;
      el.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
      el.classList.remove("flash");
      void el.offsetWidth;
      el.classList.add("flash");
    };
    go();
    addEventListener("hashchange", go);
    return () => removeEventListener("hashchange", go);
  }, []);
}

/** The id of the section nearest the top of the viewport. */
function useScrollSpy(ids: string[]) {
  const [active, setActive] = useState<string | null>(null);
  const key = ids.join(" ");
  useEffect(() => {
    const seen = new Map<string, boolean>();
    const io = new IntersectionObserver((entries) => {
      for (const e of entries) seen.set(e.target.id, e.isIntersecting);
      const first = key.split(" ").find((id) => seen.get(id));
      if (first) setActive(first);
    }, { rootMargin: "-80px 0px -60% 0px" });
    for (const id of key.split(" ")) { const el = document.getElementById(id); if (el) io.observe(el); }
    return () => io.disconnect();
  }, [key]);
  return active;
}

export default function HelpView() {
  const [query, setQuery] = useState("");
  const q = query.trim().toLowerCase();
  const sections = useMemo(() => HELP_SECTIONS.map((s) => filter(s, q)).filter((s): s is HelpSection => !!s), [q]);
  const active = useScrollSpy(sections.map((s) => s.id));
  useHashFocus();

  return (
    <div className="help-layout">
      <nav className="help-toc" aria-label="Help topics">
        {HELP_GROUPS.map((g) => {
          const items = sections.filter((s) => s.group === g);
          if (!items.length) return null;
          return (
            <div key={g} className="help-toc-group">
              <h2>{g}</h2>
              <ul>
                {items.map((s) => (
                  <li key={s.id}><a href={"#" + s.id} aria-current={active === s.id ? "location" : undefined}>{s.title}</a></li>
                ))}
              </ul>
            </div>
          );
        })}
      </nav>
      <div className="help-main">
        <div className="help-search">
          <label htmlFor="help-q" className="sr-only">Search help</label>
          <input id="help-q" type="search" placeholder="Search help, for example “adopt” or “PBIGEN150”" value={query} onChange={(e) => setQuery(e.target.value)} />
          <span className="sr-only" role="status">{q ? `${sections.length} ${sections.length === 1 ? "topic" : "topics"} match` : ""}</span>
        </div>
        {sections.length === 0 && (
          <div className="card"><EmptyState icon="view" title="No results">Nothing in Help mentions “{query.trim()}”. Try a shorter word, or a PBIGEN code.</EmptyState></div>
        )}
        {HELP_GROUPS.map((g) => {
          const items = sections.filter((s) => s.group === g);
          if (!items.length) return null;
          return (
            <div key={g} className="help-group">
              <p className="help-group-label">{g}</p>
              {items.map((s) => (
                <section key={s.id} id={s.id} className="card help-section" aria-labelledby={s.id + "-h"}>
                  <h2 id={s.id + "-h"}>
                    {mark(s.title, q)}
                    <a className="help-anchor" href={"#" + s.id} aria-label={"Link to " + s.title}>#</a>
                  </h2>
                  {s.body.map((b, i) => <Block key={i} b={b} q={q} />)}
                </section>
              ))}
            </div>
          );
        })}
      </div>
    </div>
  );
}
