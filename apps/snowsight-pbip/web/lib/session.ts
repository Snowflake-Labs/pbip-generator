// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { createCipheriv, createDecipheriv, createHash, randomBytes } from "node:crypto";
import { AppError } from "./errors";

function key(secret: string | undefined): Buffer {
  if (!secret || secret.length < 16) throw new AppError(500, "CONFIG", "PBIPGEN_SESSION_KEY is missing or too short.");
  return createHash("sha256").update(secret).digest();
}

/** AES-256-GCM, base64url(iv | tag | ciphertext). */
export function seal(value: unknown, secret: string | undefined): string {
  const iv = randomBytes(12);
  const cipher = createCipheriv("aes-256-gcm", key(secret), iv);
  const data = Buffer.concat([cipher.update(JSON.stringify(value), "utf8"), cipher.final()]);
  return Buffer.concat([iv, cipher.getAuthTag(), data]).toString("base64url");
}

/** Returns null for anything tampered, truncated or sealed under another key: fail closed. */
export function open<T>(sealed: string | undefined, secret: string | undefined): T | null {
  if (!sealed) return null;
  try {
    const raw = Buffer.from(sealed, "base64url");
    if (raw.length < 29) return null;
    const decipher = createDecipheriv("aes-256-gcm", key(secret), raw.subarray(0, 12));
    decipher.setAuthTag(raw.subarray(12, 28));
    const text = Buffer.concat([decipher.update(raw.subarray(28)), decipher.final()]).toString("utf8");
    return JSON.parse(text) as T;
  } catch {
    return null;
  }
}

export function readCookie(request: Request, name: string): string | undefined {
  for (const part of (request.headers.get("cookie") ?? "").split(";")) {
    const [k, ...v] = part.trim().split("=");
    if (k === name) return v.join("=");
  }
  return undefined;
}

export function setCookie(name: string, value: string, maxAgeSeconds: number): string {
  return `${name}=${value}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=${maxAgeSeconds}`;
}

export function clearCookie(name: string): string {
  return setCookie(name, "", 0);
}

/** State-changing routes need the custom header (not sendable cross-site without CORS) and a same-origin Origin. */
export function checkCsrf(request: Request): void {
  if (request.headers.get("x-pbipgen-csrf") !== "1") throw new AppError(403, "CSRF", "Missing CSRF header.");
  const origin = request.headers.get("origin");
  const host = request.headers.get("host");
  if (origin && host && new URL(origin).host !== host) throw new AppError(403, "CSRF", "Cross-origin request refused.");
}
