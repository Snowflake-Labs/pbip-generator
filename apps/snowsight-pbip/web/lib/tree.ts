// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

export interface ViewRef {
  fqn: string;
  name: string;
  database: string;
  schema: string;
}

export interface SchemaNode {
  name: string;
  views: ViewRef[];
}

export interface DatabaseNode {
  name: string;
  schemas: SchemaNode[];
}

export function buildTree(views: ViewRef[]): DatabaseNode[] {
  const dbs = new Map<string, Map<string, ViewRef[]>>();
  for (const v of views) {
    const schemas = dbs.get(v.database) ?? new Map<string, ViewRef[]>();
    schemas.set(v.schema, [...(schemas.get(v.schema) ?? []), v]);
    dbs.set(v.database, schemas);
  }
  return [...dbs.entries()]
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, schemas]) => ({
      name,
      schemas: [...schemas.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([schemaName, vs]) => ({ name: schemaName, views: vs.sort((a, b) => a.name.localeCompare(b.name)) })),
    }));
}

/** Keeps the views whose database, schema or name contains every whitespace-separated term. */
export function filterViews(views: ViewRef[], query: string): ViewRef[] {
  const terms = query.toLowerCase().split(/\s+/).filter(Boolean);
  if (terms.length === 0) return views;
  return views.filter((v) => {
    const haystack = (v.database + "." + v.schema + "." + v.name).toLowerCase();
    return terms.every((t) => haystack.includes(t));
  });
}

export function countViews(db: DatabaseNode): number {
  return db.schemas.reduce((n, s) => n + s.views.length, 0);
}
