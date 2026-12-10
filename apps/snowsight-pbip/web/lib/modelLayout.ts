// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export interface ModelColumn { name: string; type: string; role: string; hidden: boolean; key: boolean }
export interface ModelTable { name: string; mode: string; columns?: ModelColumn[]; measures?: string[] }
export interface ModelRelationship {
  from_table: string; from_column: string; to_table: string; to_column: string;
  active: boolean; cross_filter: string; to_cardinality: string;
}

export const NODE_WIDTH = 220;
export const HEADER_HEIGHT = 30;
export const ROW_HEIGHT = 20;
export const MAX_ROWS = 12;
const GAP_X = 90;
const GAP_Y = 50;

export interface NodeBox { name: string; x: number; y: number; width: number; height: number; shown: number; hidden: number }

export function rowCount(t: ModelTable): number {
  return (t.columns?.length ?? 0) + (t.measures?.length ?? 0);
}

export function nodeHeight(t: ModelTable): number {
  const rows = rowCount(t);
  const shown = Math.min(rows, MAX_ROWS);
  return HEADER_HEIGHT + Math.max(shown, 1) * ROW_HEIGHT + (rows > MAX_ROWS ? ROW_HEIGHT : 0) + 8;
}

/** Layered layout: tables that are only ever on the "one" side go on top, the many-side (fact) tables below. */
export function layoutModel(tables: ModelTable[], relationships: ModelRelationship[]): NodeBox[] {
  const names = new Set(tables.map((t) => t.name));
  const rels = relationships.filter((r) => names.has(r.from_table) && names.has(r.to_table) && r.from_table !== r.to_table);
  const level = new Map<string, number>(tables.map((t) => [t.name, 0]));
  // Push a many-side table below its one-side table; bounded so cycles terminate.
  for (let pass = 0; pass < tables.length; pass++) {
    let changed = false;
    for (const r of rels) {
      const want = (level.get(r.to_table) ?? 0) + 1;
      if ((level.get(r.from_table) ?? 0) < want) { level.set(r.from_table, want); changed = true; }
    }
    if (!changed) break;
    if (pass === tables.length - 1) for (const t of tables) level.set(t.name, Math.min(level.get(t.name) ?? 0, tables.length));
  }
  const rows = new Map<number, ModelTable[]>();
  for (const t of tables) {
    const l = level.get(t.name) ?? 0;
    rows.set(l, [...(rows.get(l) ?? []), t]);
  }
  const boxes: NodeBox[] = [];
  let y = 0;
  const maxCount = Math.max(1, ...[...rows.values()].map((r) => r.length));
  const totalWidth = maxCount * NODE_WIDTH + (maxCount - 1) * GAP_X;
  for (const l of [...rows.keys()].sort((a, b) => a - b)) {
    const row = (rows.get(l) ?? []).sort((a, b) => a.name.localeCompare(b.name));
    const rowWidth = row.length * NODE_WIDTH + (row.length - 1) * GAP_X;
    let x = (totalWidth - rowWidth) / 2;
    let tallest = 0;
    for (const t of row) {
      const height = nodeHeight(t);
      const total = rowCount(t);
      boxes.push({ name: t.name, x, y, width: NODE_WIDTH, height, shown: Math.min(total, MAX_ROWS), hidden: Math.max(0, total - MAX_ROWS) });
      x += NODE_WIDTH + GAP_X;
      tallest = Math.max(tallest, height);
    }
    y += tallest + GAP_Y;
  }
  return boxes;
}

export interface Point { x: number; y: number }
export interface EdgeGeometry { from: Point; to: Point; path: string; fromDir: Point; toDir: Point }

function anchor(b: NodeBox, side: "left" | "right" | "top" | "bottom"): { p: Point; d: Point } {
  switch (side) {
    case "left": return { p: { x: b.x, y: b.y + b.height / 2 }, d: { x: -1, y: 0 } };
    case "right": return { p: { x: b.x + b.width, y: b.y + b.height / 2 }, d: { x: 1, y: 0 } };
    case "top": return { p: { x: b.x + b.width / 2, y: b.y }, d: { x: 0, y: -1 } };
    default: return { p: { x: b.x + b.width / 2, y: b.y + b.height }, d: { x: 0, y: 1 } };
  }
}

/** A curve from box `a` (many side) to box `b` (one side), leaving each box on the side that faces the other. */
export function edgePath(a: NodeBox, b: NodeBox): EdgeGeometry {
  const dx = b.x + b.width / 2 - (a.x + a.width / 2);
  const dy = b.y + b.height / 2 - (a.y + a.height / 2);
  const horizontal = Math.abs(dx) > Math.abs(dy) && Math.abs(dx) > (a.width + b.width) / 2;
  const [sa, sb] = horizontal
    ? (dx > 0 ? (["right", "left"] as const) : (["left", "right"] as const))
    : (dy > 0 ? (["bottom", "top"] as const) : (["top", "bottom"] as const));
  const from = anchor(a, sa);
  const to = anchor(b, sb);
  const k = Math.max(30, Math.hypot(to.p.x - from.p.x, to.p.y - from.p.y) / 3);
  const c1 = { x: from.p.x + from.d.x * k, y: from.p.y + from.d.y * k };
  const c2 = { x: to.p.x + to.d.x * k, y: to.p.y + to.d.y * k };
  const path = `M${from.p.x},${from.p.y} C${c1.x},${c1.y} ${c2.x},${c2.y} ${to.p.x},${to.p.y}`;
  return { from: from.p, to: to.p, path, fromDir: from.d, toDir: to.d };
}

/** Import/DirectQuery across a relationship is "limited" in Power BI, so it is drawn dashed. */
export function isLimited(r: ModelRelationship, modeOf: (table: string) => string): boolean {
  const a = modeOf(r.from_table);
  const b = modeOf(r.to_table);
  return (a === "import" && b === "directQuery") || (a === "directQuery" && b === "import");
}

export function fitView(boxes: NodeBox[], width: number, height: number): { x: number; y: number; k: number } {
  if (boxes.length === 0) return { x: 0, y: 0, k: 1 };
  const minX = Math.min(...boxes.map((b) => b.x));
  const minY = Math.min(...boxes.map((b) => b.y));
  const maxX = Math.max(...boxes.map((b) => b.x + b.width));
  const maxY = Math.max(...boxes.map((b) => b.y + b.height));
  const pad = 24;
  const k = Math.min(1, (width - 2 * pad) / (maxX - minX), (height - 2 * pad) / (maxY - minY));
  return { k, x: (width - (maxX - minX) * k) / 2 - minX * k, y: (height - (maxY - minY) * k) / 2 - minY * k };
}
