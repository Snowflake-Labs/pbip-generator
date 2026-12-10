// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

const GATEWAY: Record<number, string> = {
  502: "The service is not reachable right now (it may be restarting). Try again in a minute.",
  503: "The service is not reachable right now (it may be restarting). Try again in a minute.",
  504: "The service did not answer in time; it may still be working. Try again in a moment.",
};

export async function api<T>(path: string, body?: unknown, signal?: AbortSignal): Promise<T> {
  const init: RequestInit =
    body === undefined
      ? { signal }
      : { method: "POST", headers: { "content-type": "application/json", "x-pbipgen-csrf": "1" }, body: JSON.stringify(body), signal };
  const r = await fetch(path, init);
  const raw = await r.text();
  let j: (T & { error?: { code?: string; message: string } }) | undefined;
  try {
    j = JSON.parse(raw) as T & { error?: { code?: string; message: string } };
  } catch {
    // The SPCS gateway answers with plain text (e.g. "upstream request timeout") when it cuts a request.
    throw new Error(GATEWAY[r.status] ?? "Unexpected response from the service (HTTP " + r.status + ").");
  }
  if (!r.ok) throw new Error((j.error?.code ? j.error.code + ": " : "") + (j.error?.message ?? "Request failed"));
  return j;
}
