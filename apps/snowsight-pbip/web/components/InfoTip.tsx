// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import Link from "next/link";
import { Children, cloneElement, isValidElement, useCallback, useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import type { ReactElement, ReactNode } from "react";
import { createPortal } from "react-dom";
import { TIPS, type TipKey } from "@/lib/helpText";

const OPEN_DELAY = 150;
const CLOSE_GRACE = 120;
const GAP = 8;
const EDGE = 8;
const FOCUSABLE = "button, a[href], input, select, textarea, [tabindex]";
// Interactive elements already look clickable; everything else gets a dotted underline so readers know a tip is there.
const PLAIN = new Set(["button", "a", "input", "select", "textarea"]);

/** Renders `code` spans; drops [label](#id) link syntax to its label, since tooltips are not the place for many links. */
export function inline(text: string): ReactNode[] {
  return text
    .replace(/\[([^\]]+)\]\(#[^)]+\)/g, "$1")
    .split(/(`[^`]+`)/)
    .map((part, i) => (part.startsWith("`") && part.endsWith("`") && part.length > 1 ? <code key={i}>{part.slice(1, -1)}</code> : part));
}

/** Marks text-like children with `.has-tip`; buttons, links and chips are left as they are. */
function decorate(children: ReactNode): ReactNode {
  return Children.map(children, (c) => {
    if (typeof c === "string" || typeof c === "number") return <span className="has-tip">{c}</span>;
    if (!isValidElement(c) || typeof c.type !== "string" || PLAIN.has(c.type)) return c;
    const el = c as ReactElement<{ className?: string }>;
    if (/\bchip\b/.test(el.props.className ?? "")) return c;
    return cloneElement(el, { className: ((el.props.className ?? "") + " has-tip").trim() });
  });
}

export interface InfoTipProps {
  /** A key in `TIPS`; or pass `text` (and `more`) for ad-hoc copy. */
  tip?: TipKey;
  text?: string;
  more?: string;
  /** The element the tip explains; hovering it (or focusing it from the keyboard) shows the tip. */
  children: ReactNode;
}

type Pos = { top: number; left: number; below: boolean; arrow: number };

/** Shows a short explanation, with an optional "Learn more" link to Help, while its children are hovered or keyboard-focused. */
export default function InfoTip({ tip, text, more, children }: InfoTipProps) {
  const entry = tip ? TIPS[tip] : undefined;
  const body = text ?? entry?.text ?? "";
  const anchor = more ?? entry?.more;
  const id = useId();
  const descId = id + "-d";
  const wrap = useRef<HTMLSpanElement>(null);
  const bubble = useRef<HTMLDivElement>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState<Pos | null>(null);
  const [mounted, setMounted] = useState(false);
  useEffect(() => setMounted(true), []);

  const clear = () => { if (timer.current) { clearTimeout(timer.current); timer.current = null; } };
  const show = useCallback((delay: number) => { clear(); timer.current = setTimeout(() => setOpen(true), delay); }, []);
  const hide = useCallback((delay: number) => {
    clear();
    timer.current = setTimeout(() => { setOpen(false); setPos(null); }, delay);
  }, []);
  useEffect(() => clear, []);

  // Screen readers get the text as the description of the control the tip is about: a label's control, or the first focusable child.
  useEffect(() => {
    const root = wrap.current;
    if (!root || !body) return;
    const label = root.querySelector("label[for]");
    const target = (label && document.getElementById(label.getAttribute("for") ?? "")) || root.querySelector(FOCUSABLE);
    if (!target) return;
    const ids = (target.getAttribute("aria-describedby") ?? "").split(" ").filter(Boolean);
    if (!ids.includes(descId)) target.setAttribute("aria-describedby", [...ids, descId].join(" "));
    return () => {
      const rest = (target.getAttribute("aria-describedby") ?? "").split(" ").filter((x) => x && x !== descId);
      if (rest.length) target.setAttribute("aria-describedby", rest.join(" "));
      else target.removeAttribute("aria-describedby");
    };
  }, [body, descId]);

  const place = useCallback(() => {
    const root = wrap.current;
    const t = bubble.current?.getBoundingClientRect();
    if (!root || !t) return;
    // The wrapper is display: contents and has no box of its own, so measure what it contains.
    const range = document.createRange();
    range.selectNodeContents(root);
    const b = range.getBoundingClientRect();
    const vw = window.innerWidth;
    const centre = b.left + b.width / 2;
    const left = Math.min(Math.max(centre - t.width / 2, EDGE), Math.max(vw - t.width - EDGE, EDGE));
    const below = b.top - t.height - GAP < EDGE;
    const top = below ? b.bottom + GAP : b.top - t.height - GAP;
    setPos({ top, left, below, arrow: Math.min(Math.max(centre - left, 12), t.width - 12) });
  }, []);

  useLayoutEffect(() => { if (open) place(); }, [open, place]);
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") hide(0); };
    const onMove = () => place();
    document.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onMove, true);
    window.addEventListener("resize", onMove);
    return () => {
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onMove, true);
      window.removeEventListener("resize", onMove);
    };
  }, [open, hide, place]);

  if (!body) return <>{children}</>;

  return (
    <span
      ref={wrap}
      className="tip-anchor"
      onMouseEnter={() => show(OPEN_DELAY)}
      onMouseLeave={() => hide(CLOSE_GRACE)}
      onFocus={(e) => { if (e.target.matches(":focus-visible")) show(0); }}
      onBlur={() => hide(CLOSE_GRACE)}
      // The bubble is portalled but still a React child, so its events bubble here too; only a press on the trigger closes it.
      onPointerDown={(e) => { if (!bubble.current?.contains(e.target as Node)) hide(0); }}
    >
      {decorate(children)}
      <span id={descId} hidden>{body.replace(/\[([^\]]+)\]\(#[^)]+\)/g, "$1").replace(/`/g, "")}</span>
      {mounted && open && createPortal(
        <div
          ref={bubble}
          id={id}
          role="tooltip"
          className={"infotip-bubble" + (pos?.below ? " below" : "")}
          style={pos ? { top: pos.top, left: pos.left, ["--arrow" as string]: pos.arrow + "px" } : { top: 0, left: 0, visibility: "hidden" }}
          onMouseEnter={clear}
          onMouseLeave={() => hide(CLOSE_GRACE)}
        >
          <span>{inline(body)}</span>
          {anchor && <Link className="infotip-more" href={"/help#" + anchor} onClick={() => hide(0)}>Learn more →</Link>}
        </div>,
        document.body,
      )}
    </span>
  );
}

/** A field label that explains itself on hover. */
export function TipLabel({ htmlFor, tip, children, id }: { htmlFor?: string; tip: TipKey; children: ReactNode; id?: string }) {
  return (
    <InfoTip tip={tip}>
      <label htmlFor={htmlFor} id={id}>{children}</label>
    </InfoTip>
  );
}
