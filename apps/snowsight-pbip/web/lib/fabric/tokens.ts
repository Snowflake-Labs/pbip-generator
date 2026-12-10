// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from "node:fs";
import { AppError } from "../errors";
import { redactor } from "../redact";

export type Audience = "fabric" | "powerbi";
export const SCOPES: Record<Audience, string> = {
  fabric: "https://api.fabric.microsoft.com/.default",
  powerbi: "https://analysis.windows.net/powerbi/api/.default",
};

export type Fetcher = (url: string, init: RequestInit) => Promise<Response>;

export interface SpConfig {
  tenantId: string;
  clientId: string;
  clientSecret: string;
}

const MARGIN_MS = 60_000;
const cache = new Map<string, { token: string; expiresAt: number }>();

export function clearTokenCache(): void {
  cache.clear();
}

// Tenant/client IDs: env var first, else a mounted generic-string secret (/secrets/FABRIC_TENANT_ID, /secrets/FABRIC_CLIENT_ID).
export function fabricIdFrom(env: Record<string, string | undefined>, which: "tenant" | "client"): string | undefined {
  const [name, dirVar, dir] =
    which === "tenant"
      ? (["PBIPGEN_TENANT_ID", "PBIPGEN_TENANT_ID_DIR", "/secrets/FABRIC_TENANT_ID"] as const)
      : (["PBIPGEN_CLIENT_ID", "PBIPGEN_CLIENT_ID_DIR", "/secrets/FABRIC_CLIENT_ID"] as const);
  if (env[name]) return env[name];
  try {
    return readFileSync((env[dirVar] ?? dir) + "/secret_string", "utf8").trim() || undefined;
  } catch {
    return undefined;
  }
}

export function loadSpConfig(
  env: Record<string, string | undefined> = process.env,
  read: (path: string) => string = (p) => readFileSync(p, "utf8"),
): SpConfig {
  const dir = env.PBIPGEN_SP_SECRET_DIR ?? "/secrets/FABRIC_SP";
  const tenantId = fabricIdFrom(env, "tenant");
  const clientId = fabricIdFrom(env, "client");
  if (!tenantId || !clientId) throw new AppError(503, "PBIGEN136", "Service-principal sign-in is not configured.");
  let clientSecret: string;
  try {
    clientSecret = read(dir + "/secret_string").trim();
  } catch {
    throw new AppError(503, "PBIGEN136", "Service-principal secret is not mounted.");
  }
  redactor.add(clientSecret);
  return { tenantId, clientId, clientSecret };
}

export function tokenUrl(tenantId: string): string {
  return "https://login.microsoftonline.com/" + encodeURIComponent(tenantId) + "/oauth2/v2.0/token";
}

export async function tokenRequest(
  fetcher: Fetcher,
  tenantId: string,
  form: Record<string, string>,
): Promise<{ access_token: string; expires_in: number; refresh_token?: string }> {
  const response = await fetcher(tokenUrl(tenantId), {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams(form).toString(),
  });
  const data = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok || typeof data.access_token !== "string") {
    throw new AppError(401, "PBIGEN136", "Microsoft sign-in was refused (" + String(data.error ?? response.status) + ").");
  }
  redactor.add(data.access_token);
  if (typeof data.refresh_token === "string") redactor.add(data.refresh_token);
  return {
    access_token: data.access_token,
    expires_in: Number(data.expires_in ?? 3600),
    refresh_token: typeof data.refresh_token === "string" ? data.refresh_token : undefined,
  };
}

export async function servicePrincipalToken(
  audience: Audience,
  config: SpConfig,
  fetcher: Fetcher = fetch,
  now: () => number = Date.now,
): Promise<string> {
  const cacheKey = config.tenantId + "/" + config.clientId + "/" + audience;
  const hit = cache.get(cacheKey);
  if (hit && hit.expiresAt - MARGIN_MS > now()) return hit.token;
  const fresh = await tokenRequest(fetcher, config.tenantId, {
    grant_type: "client_credentials",
    client_id: config.clientId,
    client_secret: config.clientSecret,
    scope: SCOPES[audience],
  });
  cache.set(cacheKey, { token: fresh.access_token, expiresAt: now() + fresh.expires_in * 1000 });
  return fresh.access_token;
}
