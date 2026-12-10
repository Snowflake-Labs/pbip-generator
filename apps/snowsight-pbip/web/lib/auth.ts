// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from "node:fs";
import { AppError, toResponse } from "./errors";
import { pollDeviceCode, startDeviceCode } from "./fabric/device";
import { fabricIdFrom, loadSpConfig, type Fetcher } from "./fabric/tokens";
import { checkCsrf, clearCookie, open, readCookie, seal, setCookie } from "./session";
import type { UserTokens } from "./fabric/device";

export const SESSION_COOKIE = "pbipgen_session";
export const DEVICE_COOKIE = "pbipgen_device";

export interface AuthConfig {
  modes: Set<"sp" | "device">;
  tenantId: string | undefined;
  clientId: string | undefined;
  sessionKey: string | undefined;
}

function sessionKeyFrom(env: Record<string, string | undefined>): string | undefined {
  if (env.PBIPGEN_SESSION_KEY) return env.PBIPGEN_SESSION_KEY;
  try {
    return readFileSync((env.PBIPGEN_SESSION_KEY_DIR ?? "/secrets/SESSION_KEY") + "/secret_string", "utf8").trim() || undefined;
  } catch {
    return undefined;
  }
}

export function loadAuthConfig(env: Record<string, string | undefined> = process.env): AuthConfig {
  const modes = new Set<"sp" | "device">();
  for (const m of (env.PBIPGEN_AUTH_MODES ?? "sp,device").split(",")) {
    if (m.trim() === "sp" || m.trim() === "device") modes.add(m.trim() as "sp" | "device");
    else console.warn("PBIPGEN_AUTH_MODES: ignoring unknown mode '" + m.trim() + "' (use sp, device).");
  }
  return { modes, tenantId: fabricIdFrom(env, "tenant"), clientId: fabricIdFrom(env, "client"), sessionKey: sessionKeyFrom(env) };
}

export function userTokensFrom(request: Request, config: AuthConfig): UserTokens | null {
  return open<UserTokens>(readCookie(request, SESSION_COOKIE), config.sessionKey);
}

function requireDevice(config: AuthConfig): { tenantId: string; clientId: string } {
  if (!config.modes.has("device")) throw new AppError(403, "AUTH_DISABLED", "Device sign-in is disabled by the admin.");
  if (!config.tenantId || !config.clientId) throw new AppError(503, "PBIGEN136", "Device sign-in is not configured.");
  return { tenantId: config.tenantId, clientId: config.clientId };
}

export async function handleDeviceStart(
  request: Request,
  fetcher: Fetcher = fetch,
  config: AuthConfig = loadAuthConfig(),
): Promise<Response> {
  try {
    checkCsrf(request);
    const { tenantId, clientId } = requireDevice(config);
    const start = await startDeviceCode(fetcher, tenantId, clientId);
    const sealed = seal({ deviceCode: start.deviceCode }, config.sessionKey);
    return new Response(
      JSON.stringify({ userCode: start.userCode, verificationUri: start.verificationUri, interval: start.interval }),
      { status: 200, headers: { "content-type": "application/json", "set-cookie": setCookie(DEVICE_COOKIE, sealed, start.expiresIn) } },
    );
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleDevicePoll(
  request: Request,
  fetcher: Fetcher = fetch,
  config: AuthConfig = loadAuthConfig(),
): Promise<Response> {
  try {
    checkCsrf(request);
    const { tenantId, clientId } = requireDevice(config);
    const pending = open<{ deviceCode: string }>(readCookie(request, DEVICE_COOKIE), config.sessionKey);
    if (!pending) throw new AppError(400, "PBIGEN136", "No device sign-in in progress.");
    const result = await pollDeviceCode(fetcher, tenantId, clientId, pending.deviceCode);
    if (result.status === "pending") return Response.json({ status: "pending" });
    const headers = new Headers({ "content-type": "application/json" });
    headers.append("set-cookie", setCookie(SESSION_COOKIE, seal(result.tokens, config.sessionKey), 8 * 3600));
    headers.append("set-cookie", clearCookie(DEVICE_COOKIE));
    return new Response(JSON.stringify({ status: "done" }), { status: 200, headers });
  } catch (error) {
    return toResponse(error);
  }
}

export interface ModeStatus { enabled: boolean; configured: boolean; reason?: string }
export interface AuthStatus { sp: ModeStatus; device: ModeStatus & { signedIn: boolean } }

export function authStatus(
  request: Request,
  config: AuthConfig = loadAuthConfig(),
  env: Record<string, string | undefined> = process.env,
  read?: (path: string) => string,
): AuthStatus {
  const missingIds = !config.tenantId || !config.clientId;
  const ids = "Ask your admin to set PBIPGEN_TENANT_ID and PBIPGEN_CLIENT_ID in app.yml, or create the FABRIC_TENANT_ID and FABRIC_CLIENT_ID objects.";

  const sp: ModeStatus = { enabled: config.modes.has("sp"), configured: false };
  if (!sp.enabled) sp.reason = "Disabled by the admin (PBIPGEN_AUTH_MODES).";
  else {
    try {
      loadSpConfig(env, read);
      sp.configured = true;
    } catch (e) {
      sp.reason = missingIds ? ids : e instanceof AppError ? e.message + " Ask your admin to create the FABRIC_SP secret." : "Not configured.";
    }
  }

  const device: AuthStatus["device"] = { enabled: config.modes.has("device"), configured: false, signedIn: false };
  if (!device.enabled) device.reason = "Disabled by the admin (PBIPGEN_AUTH_MODES).";
  else if (missingIds) device.reason = ids;
  else if (!config.sessionKey || config.sessionKey.length < 16) device.reason = "Ask your admin to create the SESSION_KEY secret (16+ characters).";
  else {
    device.configured = true;
    try {
      device.signedIn = userTokensFrom(request, config) !== null;
    } catch {
      device.signedIn = false;
    }
  }
  return { sp, device };
}

export function handleAuthStatus(request: Request, config?: AuthConfig): Response {
  try {
    return Response.json(authStatus(request, config));
  } catch (error) {
    return toResponse(error);
  }
}
