// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import snowflake from "snowflake-sdk";
import { AppError } from "./errors";
import { record } from "./timing";
import type { Row, SnowflakeClient } from "./snowflake";

// Inside the container there is no route to public OCSP responders; without this the TLS check hangs.
snowflake.configure({ disableOCSPChecks: true, logLevel: "WARN" });

/** Server-side codes and messages meaning the session is gone, so the statement never ran and can be retried. */
const DEAD_SESSION_CODES = new Set(["390111", "390112", "390114", "407002"]);
const DEAD_SESSION = /terminated connection|session (?:has |token )?expired|session no longer exists|authentication token has expired/i;

/** A connection that knows whether it is still usable and how many statements it is running. */
export interface PooledClient extends SnowflakeClient {
  broken: boolean;
  inflight: number;
  destroy(): void;
}

class StaleSession extends AppError {}

function wrap(connection: snowflake.Connection, onConnectError: AppError, init: string[] = []): PooledClient {
  let up = false;
  const connected = new Promise<void>((resolve, reject) =>
    connection.connect((err) => {
      if (err) console.error("snowflake connect failed:", err.message);
      return err ? reject(onConnectError) : resolve();
    }),
  ).then(async () => {
    for (const sqlText of init) {
      await new Promise<void>((resolve, reject) =>
        connection.execute({ sqlText, complete: (err) => (err ? reject(new AppError(502, "SNOWFLAKE", err.message)) : resolve()) }),
      );
    }
  });
  // Never leave the eager connect's rejection unhandled; callers see it through `query`.
  connected.catch(() => undefined);
  let destroyed = false;
  const client: PooledClient = {
    broken: false,
    inflight: 0,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      client.broken = true;
      connected.then(() => connection.destroy(() => undefined), () => undefined);
    },
    async query(sql, binds = []) {
      client.inflight += 1;
      try {
        if (!up) {
          const wait = performance.now();
          try {
            await connected;
          } catch (e) {
            client.broken = true;
            throw e;
          }
          // The first statement on a connection pays for the login; later ones only wait if it is still in flight.
          record("connect", performance.now() - wait);
          up = true;
        }
        const t = performance.now();
        try {
          return await new Promise<Row[]>((resolve, reject) =>
            connection.execute({
              sqlText: sql,
              binds: binds as snowflake.Binds,
              complete: (err, _stmt, rows) => {
                if (!err) return resolve((rows ?? []) as Row[]);
                const code = String((err as { code?: unknown }).code ?? "");
                if (DEAD_SESSION_CODES.has(code) || DEAD_SESSION.test(err.message)) {
                  client.broken = true;
                  return reject(new StaleSession(502, "SNOWFLAKE", err.message));
                }
                reject(new AppError(502, "SNOWFLAKE", err.message));
              },
            }),
          );
        } finally {
          record("sql", performance.now() - t);
        }
      } finally {
        client.inflight -= 1;
      }
    },
  };
  return client;
}

type Entry = { client: PooledClient; expiresAt: number };

interface Pool {
  entries: Map<string, Entry>;
  retired: Set<PooledClient>;
}

// On globalThis so `next dev` hot reloads keep the same connections instead of logging in again.
const pool: Pool = ((globalThis as { __pbipgenPool?: Pool }).__pbipgenPool ??= { entries: new Map(), retired: new Set() });

export const POOL_MAX = 50;

function retire(client: PooledClient): void {
  if (client.inflight > 0) {
    pool.retired.add(client);
    return;
  }
  pool.retired.delete(client);
  client.destroy();
}

function sweep(now: number): void {
  for (const c of pool.retired) if (c.inflight === 0) retire(c);
  for (const [key, e] of pool.entries) {
    if (e.expiresAt <= now || e.client.broken) {
      pool.entries.delete(key);
      retire(e.client);
    }
  }
}

function acquire(key: string, ttlMs: number, make: () => PooledClient): PooledClient {
  const now = Date.now();
  sweep(now);
  const hit = pool.entries.get(key);
  if (hit) {
    // Re-insert so the Map's order stays least-recently-used first.
    pool.entries.delete(key);
    pool.entries.set(key, hit);
    return hit.client;
  }
  const client = make();
  pool.entries.set(key, { client, expiresAt: now + ttlMs });
  while (pool.entries.size > POOL_MAX) {
    const [oldest, e] = pool.entries.entries().next().value as [string, Entry];
    pool.entries.delete(oldest);
    retire(e.client);
  }
  return client;
}

function drop(key: string, client: PooledClient): void {
  if (pool.entries.get(key)?.client === client) pool.entries.delete(key);
  retire(client);
}

/** A client that borrows the pooled connection for `key` per statement, retrying once on a fresh one if the session died. */
function pooled(key: string, ttlMs: number, make: () => PooledClient): SnowflakeClient {
  return {
    async query(sql, binds) {
      for (let attempt = 0; ; attempt++) {
        const client = acquire(key, ttlMs, make);
        try {
          return await client.query(sql, binds);
        } catch (e) {
          if (client.broken) drop(key, client);
          if (attempt === 0 && e instanceof StaleSession) continue;
          throw e;
        }
      }
    },
  };
}

/** Closes every pooled connection. For tests and shutdown. */
export function resetPool(): void {
  for (const e of pool.entries.values()) retire(e.client);
  pool.entries.clear();
}

export function poolSize(): number {
  return pool.entries.size;
}

/** Test seam: pools connections made by `make` exactly as the real connectors do. */
export function pooledFor(key: string, ttlMs: number, make: () => PooledClient): SnowflakeClient {
  return pooled(key, ttlMs, make);
}

export { wrap as wrapConnection };

/** How long a caller's connection is reused. Caller tokens live about two minutes, so stay well inside that. */
const CALLER_TTL_MS = Number(process.env.PBIPGEN_CALLER_CONN_TTL_MS ?? 90_000);

/**
 * A connection that authenticates with the caller's own token, so every statement runs under the
 * caller's role. SAR requires `<session token>.<caller token>`: the session token is a file that
 * rotates, so it is read fresh per request. Connections are reused only for the same caller token
 * (and session token): the pool key is a hash of both, so no connection is ever shared across callers.
 */
export function connectAsCaller(callerToken: string): SnowflakeClient {
  const account = process.env.SNOWFLAKE_ACCOUNT;
  if (!account) throw new AppError(500, "CONFIG", "SNOWFLAKE_ACCOUNT is not set.");
  const sessionTokenPath = process.env.PBIPGEN_SESSION_TOKEN_PATH ?? "/snowflake/session/token";
  let sessionToken: string;
  try {
    sessionToken = readFileSync(sessionTokenPath, "utf8").trim();
  } catch {
    throw new AppError(500, "CONFIG", "The Snowflake session token file " + sessionTokenPath + " is not readable. Is this running as an App Runtime service?");
  }
  const token = `${sessionToken}.${callerToken}`;
  const key = "caller:" + createHash("sha256").update(token).digest("hex");
  return pooled(key, CALLER_TTL_MS, () =>
    wrap(
      snowflake.createConnection({
        account,
        host: process.env.SNOWFLAKE_HOST,
        authenticator: "OAUTH",
        token,
        warehouse: process.env.SNOWFLAKE_WAREHOUSE,
      }),
      new AppError(401, "UNAUTHENTICATED", "Snowflake rejected the caller token."),
    ),
  );
}

/** Local development only: a named profile from ~/.snowflake/connections.toml, kept open across requests. Refused in production builds. */
export function connectFromProfile(name: string): SnowflakeClient {
  if (process.env.NODE_ENV === "production") {
    throw new AppError(500, "CONFIG", "PBIPGEN_DEV_CONNECTION is for local development only.");
  }
  return pooled("profile:" + name, Number.POSITIVE_INFINITY, () => {
    process.env.SNOWFLAKE_DEFAULT_CONNECTION_NAME = name;
    return wrap(snowflake.createConnection(), new AppError(401, "UNAUTHENTICATED", "Snowflake rejected the dev connection."), devSessionInit());
  });
}

/** A dev profile otherwise carries every role the user holds through secondary roles, which hides role-gated behaviour (a viewer would act as an admin). */
export function devSessionInit(env: Record<string, string | undefined> = process.env): string[] {
  return env.PBIPGEN_DEV_SECONDARY_ROLES?.toUpperCase() === "ALL" ? [] : ["USE SECONDARY ROLES NONE"];
}
