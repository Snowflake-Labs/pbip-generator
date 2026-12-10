// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "../errors";
import { redactor } from "../redact";
import { SCOPES, tokenRequest, tokenUrl, type Audience, type Fetcher } from "./tokens";

export interface DeviceStart {
  deviceCode: string;
  userCode: string;
  verificationUri: string;
  expiresIn: number;
  interval: number;
}

const OFFLINE = " offline_access";

export async function startDeviceCode(fetcher: Fetcher, tenantId: string, clientId: string): Promise<DeviceStart> {
  const url = tokenUrl(tenantId).replace("/token", "/devicecode");
  const response = await fetcher(url, {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: clientId, scope: SCOPES.fabric + OFFLINE }).toString(),
  });
  const d = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (!response.ok || typeof d.device_code !== "string") {
    throw new AppError(401, "PBIGEN136", "Could not start Microsoft device sign-in.");
  }
  redactor.add(d.device_code);
  return {
    deviceCode: d.device_code,
    userCode: String(d.user_code),
    verificationUri: String(d.verification_uri),
    expiresIn: Number(d.expires_in ?? 900),
    interval: Number(d.interval ?? 5),
  };
}

export interface UserTokens {
  refreshToken: string;
  access: Partial<Record<Audience, { token: string; expiresAt: number }>>;
}

export type PollResult = { status: "pending" } | { status: "done"; tokens: UserTokens };

export async function pollDeviceCode(
  fetcher: Fetcher,
  tenantId: string,
  clientId: string,
  deviceCode: string,
  now: () => number = Date.now,
): Promise<PollResult> {
  const response = await fetcher(tokenUrl(tenantId), {
    method: "POST",
    headers: { "content-type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      grant_type: "urn:ietf:params:oauth:grant-type:device_code",
      client_id: clientId,
      device_code: deviceCode,
    }).toString(),
  });
  const d = (await response.json().catch(() => ({}))) as Record<string, unknown>;
  if (d.error === "authorization_pending" || d.error === "slow_down") return { status: "pending" };
  if (!response.ok || typeof d.access_token !== "string" || typeof d.refresh_token !== "string") {
    throw new AppError(401, "PBIGEN136", "Device sign-in failed (" + String(d.error ?? response.status) + ").");
  }
  redactor.add(d.access_token);
  redactor.add(d.refresh_token);
  return {
    status: "done",
    tokens: {
      refreshToken: d.refresh_token,
      access: { fabric: { token: d.access_token, expiresAt: now() + Number(d.expires_in ?? 3600) * 1000 } },
    },
  };
}

/** A user's token for one audience, refreshing (and rotating the refresh token) when stale. */
export async function userToken(
  fetcher: Fetcher,
  tenantId: string,
  clientId: string,
  tokens: UserTokens,
  audience: Audience,
  now: () => number = Date.now,
): Promise<{ token: string; tokens: UserTokens }> {
  const hit = tokens.access[audience];
  if (hit && hit.expiresAt - 60_000 > now()) return { token: hit.token, tokens };
  const fresh = await tokenRequest(fetcher, tenantId, {
    grant_type: "refresh_token",
    client_id: clientId,
    refresh_token: tokens.refreshToken,
    scope: SCOPES[audience] + OFFLINE,
  });
  const next: UserTokens = {
    refreshToken: fresh.refresh_token ?? tokens.refreshToken,
    access: { ...tokens.access, [audience]: { token: fresh.access_token, expiresAt: now() + fresh.expires_in * 1000 } },
  };
  return { token: fresh.access_token, tokens: next };
}
