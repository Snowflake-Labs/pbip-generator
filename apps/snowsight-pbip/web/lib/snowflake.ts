// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "./errors";
import type { AppConfig } from "./config";
import { e2eHook } from "./e2e";
import { scopeKey } from "./serverCache";
import { span } from "./timing";

export type Row = Record<string, unknown>;

/** The only way routes reach Snowflake: bound parameters, as the caller. */
export interface SnowflakeClient {
  query(sql: string, binds?: unknown[]): Promise<Row[]>;
}

export type ClientFactory = (callerToken: string) => SnowflakeClient;

let factory: ClientFactory | undefined;

export function setClientFactory(next: ClientFactory | undefined): void {
  factory = next;
}

/** Times statements on injected clients; the real connectors time their own (connect and sql separately). */
function timedClient(client: SnowflakeClient): SnowflakeClient {
  return { query: (sql, binds) => span("sql", () => client.query(sql, binds)) };
}

/**
 * Who is asking, for keying server-side caches: a hash of the dev profile name or the caller token.
 * Null when a test client is injected, so tests never see each other's cached results.
 */
export function callerScope(request: Request, config: AppConfig): string | null {
  if (factory || e2eHook()) return null;
  const devProfile = process.env.PBIPGEN_DEV_CONNECTION;
  if (devProfile && process.env.NODE_ENV !== "production") return "profile:" + devProfile;
  const token = request.headers.get(config.callerTokenHeader);
  return token ? "caller:" + scopeKey(token) : null;
}

export async function clientFor(request: Request, config: AppConfig): Promise<SnowflakeClient> {
  const devProfile = process.env.PBIPGEN_DEV_CONNECTION;
  if (devProfile && !factory && process.env.NODE_ENV !== "production") {
    const { connectFromProfile } = await import("./connector");
    return connectFromProfile(devProfile);
  }
  const token = request.headers.get(config.callerTokenHeader);
  if (!token) {
    throw new AppError(401, "UNAUTHENTICATED", "No caller identity on the request.");
  }
  const hook = e2eHook();
  if (hook && !factory) return timedClient(hook.snowflake);
  if (!factory) {
    const { connectAsCaller } = await import("./connector");
    return connectAsCaller(token);
  }
  return timedClient(factory(token));
}
