// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0
"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { TABLE_MODES, type TableMode } from "@/lib/overlay";
import {
  edgePath, fitView, HEADER_HEIGHT, isLimited, layoutModel, ROW_HEIGHT,
  type ModelRelationship, type ModelTable, type NodeBox,
} from "@/lib/modelLayout";

interface Props {
  tables: ModelTable[];
  relationships: ModelRelationship[];
  overrides: Record<string, TableMode>;
  onOverride: (table: string, mode: TableMode | null) => void;
}

const GLYPH_TITLE: Record<string, string> = {
  key: "Key column",
  hid: "Hidden column (hidden from report view in Power BI)",
  fx: "Measure (DAX)",
  "#": "Numeric fact column",
};

const LABEL: Record<TableMode, string> = { import: "Import", directQuery: "DirectQuery", dual: "Dual" };
const HEIGHT = 520;

interface View { x: number; y: number; k: number }

function Foot({ at, dir }: { at: { x: number; y: number }; dir: { x: number; y: number } }) {
  const px = -dir.y, py = dir.x;
  const bx = at.x + dir.x * 14, by = at.y + dir.y * 14;
  return (
    <g stroke="currentColor" strokeWidth={1.5} fill="none">
      <line x1={bx + px * 7} y1={by + py * 7} x2={at.x} y2={at.y} />
      <line x1={bx} y1={by} x2={at.x} y2={at.y} />
      <line x1={bx - px * 7} y1={by - py * 7} x2={at.x} y2={at.y} />
    </g>
  );
}

function One({ at, dir }: { at: { x: number; y: number }; dir: { x: number; y: number } }) {
  const px = -dir.y, py = dir.x;
  const bx = at.x + dir.x * 10, by = at.y + dir.y * 10;
  return (
    <g stroke="currentColor" strokeWidth={1.5} fill="none">
      <line x1={bx + px * 6} y1={by + py * 6} x2={bx - px * 6} y2={by - py * 6} />
      <text x={at.x + dir.x * 22 + px * 10} y={at.y + dir.y * 22 + py * 10 + 4} fontSize={11} fill="currentColor" stroke="none" className="d-text" style={{ fill: "currentColor" }} textAnchor="middle">1</text>
    </g>
  );
}

function Arrow({ at, toward }: { at: { x: number; y: number }; toward: { x: number; y: number } }) {
  const len = Math.hypot(toward.x, toward.y) || 1;
  const dx = toward.x / len, dy = toward.y / len;
  const pts = [[at.x + dx * 7, at.y + dy * 7], [at.x - dx * 5 - dy * 6, at.y - dy * 5 + dx * 6], [at.x - dx * 5 + dy * 6, at.y - dy * 5 - dx * 6]];
  return <polygon points={pts.map((p) => p.join(",")).join(" ")} fill="currentColor" />;
}

export default function ModelDiagram({ tables, relationships, overrides, onOverride }: Props) {
  const base = useMemo(() => layoutModel(tables, relationships), [tables, relationships]);
  const [moved, setMoved] = useState<Record<string, { x: number; y: number }>>({});
  const [view, setView] = useState<View>({ x: 0, y: 0, k: 1 });
  const [selected, setSelected] = useState<string | null>(null);
  const svg = useRef<SVGSVGElement>(null);
  const drag = useRef<{ kind: "pan" | "node"; name?: string; sx: number; sy: number; ox: number; oy: number } | null>(null);

  const boxes: NodeBox[] = base.map((b) => ({ ...b, ...(moved[b.name] ?? {}) }));
  const byName = new Map(boxes.map((b) => [b.name, b]));
  const modeOf = (n: string) => overrides[n] ?? tables.find((t) => t.name === n)?.mode ?? "import";

  const fit = useCallback(() => {
    const w = svg.current?.clientWidth ?? 900;
    setView(fitView(base, w, HEIGHT));
  }, [base]);
  useEffect(() => { setMoved({}); fit(); }, [fit]);

  const zoomAt = useCallback((factor: number, cx: number, cy: number) => {
    setView((v) => {
      const k = Math.min(2.5, Math.max(0.2, v.k * factor));
      return { k, x: cx - ((cx - v.x) / v.k) * k, y: cy - ((cy - v.y) / v.k) * k };
    });
  }, []);

  useEffect(() => {
    const el = svg.current;
    if (!el) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = el.getBoundingClientRect();
      zoomAt(e.deltaY < 0 ? 1.1 : 1 / 1.1, e.clientX - r.left, e.clientY - r.top);
    };
    el.addEventListener("wheel", onWheel, { passive: false });
    return () => el.removeEventListener("wheel", onWheel);
  }, [zoomAt]);

  const onMove = (e: React.PointerEvent) => {
    const d = drag.current;
    if (!d) return;
    const dx = e.clientX - d.sx, dy = e.clientY - d.sy;
    if (d.kind === "pan") setView((v) => ({ ...v, x: d.ox + dx, y: d.oy + dy }));
    else if (d.name) setMoved((m) => ({ ...m, [d.name as string]: { x: d.ox + dx / view.k, y: d.oy + dy / view.k } }));
  };
  const endDrag = () => { drag.current = null; };

  const sel = selected ? tables.find((t) => t.name === selected) : undefined;
  const selMode = sel ? modeOf(sel.name) : "";

  return (
    <div className="diagram">
      <div className="diagram-tools" role="toolbar" aria-label="Diagram tools">
        <button onClick={() => zoomAt(1.2, 450, HEIGHT / 2)} aria-label="Zoom in">+</button>
        <button onClick={() => zoomAt(1 / 1.2, 450, HEIGHT / 2)} aria-label="Zoom out">-</button>
        <button onClick={() => { setMoved({}); fit(); }}>Fit</button>
        <span className="muted help" style={{ padding: "0 var(--s-3)" }}>Drag a table to move it. Scroll to zoom. Select a table to change its storage mode.</span>
      </div>
      <div className="diagram-wrap">
      <svg
        ref={svg}
        className="diagram-svg"
        role="group"
        aria-label="Data model diagram"
        width="100%"
        height={HEIGHT}
        onPointerMove={onMove}
        onPointerUp={endDrag}
        onPointerLeave={endDrag}
        onPointerDown={(e) => {
          if (e.target !== e.currentTarget) return;
          setSelected(null);
          drag.current = { kind: "pan", sx: e.clientX, sy: e.clientY, ox: view.x, oy: view.y };
        }}
        style={{ touchAction: "none", cursor: "grab" }}
      >
        <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
          {relationships.map((r, i) => {
            const a = byName.get(r.from_table), b = byName.get(r.to_table);
            if (!a || !b) return null;
            const g = edgePath(a, b);
            const limited = isLimited(r, modeOf);
            const dashed = !r.active || limited;
            const mid = { x: (g.from.x + g.to.x) / 2, y: (g.from.y + g.to.y) / 2 };
            const both = r.cross_filter === "bothDirections";
            const label = `${r.from_table}.${r.from_column} to ${r.to_table}.${r.to_column}, ${r.to_cardinality === "one" ? "many to one" : r.to_cardinality}, ${both ? "both directions" : "single direction"}${r.active ? "" : ", inactive"}${limited ? ", limited" : ""}`;
            return (
              <g key={i} className={"d-edge" + (limited ? " limited" : "")} aria-label={label} role="img">
                <title>{label}</title>
                <path d={g.path} fill="none" stroke="currentColor" strokeWidth={1.5} strokeDasharray={dashed ? "6 4" : undefined} style={{ stroke: "currentColor" }} />
                <Foot at={g.from} dir={g.fromDir} />
                <One at={g.to} dir={g.toDir} />
                <Arrow at={mid} toward={{ x: g.from.x - g.to.x, y: g.from.y - g.to.y }} />
                {both && <Arrow at={mid} toward={{ x: g.to.x - g.from.x, y: g.to.y - g.from.y }} />}
              </g>
            );
          })}
          {boxes.map((b) => {
            const t = tables.find((x) => x.name === b.name);
            if (!t) return null;
            const mode = modeOf(b.name);
            const rows = [
              ...(t.columns ?? []).map((c) => ({ text: c.name, glyph: c.key ? "key" : c.hidden ? "hid" : c.role === "fact" ? "#" : "", dim: c.hidden })),
              ...(t.measures ?? []).map((m) => ({ text: m, glyph: "fx", dim: false })),
            ].slice(0, b.shown);
            const isSel = selected === b.name;
            return (
              <g
                key={b.name}
                className={"d-node" + (isSel ? " selected" : "")}
                transform={`translate(${b.x} ${b.y})`}
                tabIndex={0}
                role="button"
                aria-label={`Table ${b.name}, ${LABEL[mode as TableMode] ?? mode}`}
                aria-pressed={isSel}
                style={{ cursor: "move", outline: "none" }}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSelected(b.name); } }}
                onPointerDown={(e) => {
                  e.stopPropagation();
                  (e.currentTarget as SVGGElement).setPointerCapture?.(e.pointerId);
                  setSelected(b.name);
                  drag.current = { kind: "node", name: b.name, sx: e.clientX, sy: e.clientY, ox: b.x, oy: b.y };
                }}
              >
                <rect className="d-node-body" width={b.width} height={b.height} rx={8} strokeWidth={1.5} />
                <path d={`M0,${HEADER_HEIGHT} V6 a6,6 0 0 1 6,-6 H${b.width - 6} a6,6 0 0 1 6,6 V${HEADER_HEIGHT} Z`} className="d-node-head" />
                <text className="d-text" x={10} y={20} fontSize={13} fontWeight={700}>{b.name.length > 20 ? b.name.slice(0, 19) + "…" : b.name}</text>
                <rect className={"badge-" + mode} x={b.width - 78} y={7} width={70} height={16} rx={8} />
                <text x={b.width - 43} y={19} fontSize={10} fill="#fff" textAnchor="middle" className="d-badge-text">{LABEL[mode as TableMode] ?? mode}</text>
                {rows.map((r, i) => (
                  <g key={i} transform={`translate(0 ${HEADER_HEIGHT + 4 + i * ROW_HEIGHT})`}>
                    <text className="d-glyph d-mono" x={10} y={14} fontSize={10}>{GLYPH_TITLE[r.glyph] && <title>{GLYPH_TITLE[r.glyph]}</title>}{r.glyph}</text>
                    <text className={"d-text" + (r.dim ? " d-dim" : "")} x={34} y={14} fontSize={12}>{r.text.length > 24 ? r.text.slice(0, 23) + "…" : r.text}</text>
                  </g>
                ))}
                {b.hidden > 0 && (
                  <text x={10} y={HEADER_HEIGHT + 4 + b.shown * ROW_HEIGHT + 14} fontSize={11} className="d-text d-dim">+{b.hidden} more</text>
                )}
              </g>
            );
          })}
        </g>
      </svg>
      {sel && (
        <div className="card diagram-panel" role="group" aria-label={"Storage mode for " + sel.name + " (diagram)"}>
          <strong className="mono">{sel.name}</strong>{" "}
          {TABLE_MODES.map((m) => (
            <button key={m} className={selMode === m ? "primary" : undefined} aria-pressed={selMode === m} onClick={() => onOverride(sel.name, m)}>{LABEL[m]}</button>
          ))}{" "}
          {sel.name in overrides && (
            <>
              <span className="chip">override</span>{" "}
              <button className="link" onClick={() => onOverride(sel.name, null)}>Reset</button>
            </>
          )}
        </div>
      )}
      </div>
      <p className="diagram-legend muted" aria-label="Diagram legend">
        <span className="mono">key</span> key column · <span className="mono">hid</span> hidden column · <span className="mono">fx</span> measure (DAX) · <span className="mono">#</span> numeric fact column
      </p>
    </div>
  );
}
