// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { AppError } from "../errors";
import { redactor } from "../redact";
import type { Audience } from "./tokens";

export const FABRIC_API = "https://api.fabric.microsoft.com/v1";
export const POWERBI_API = "https://api.powerbi.com/v1.0/myorg";

export interface HttpResponse {
  status: number;
  /** Lower-cased header names. */
  headers: Record<string, string>;
  text: string;
}

export type Transport = (
  method: string,
  url: string,
  headers: Record<string, string>,
  body: string | undefined,
) => Promise<HttpResponse>;

export type TokenProvider = (audience: Audience) => Promise<string>;

export const fetchTransport: Transport = async (method, url, headers, body) => {
  const response = await fetch(url, { method, headers, body });
  const out: Record<string, string> = {};
  response.headers.forEach((v, k) => (out[k.toLowerCase()] = v));
  return { status: response.status, headers: out, text: await response.text() };
};

export class FabricError extends AppError {
  constructor(code: string, readonly subject: string, message: string, readonly detail = "") {
    super(code === "PBIGEN136" ? 401 : 502, code, redactor.redact(message));
  }
}

export interface Part {
  path: string;
  payload: string;
  payloadType: "InlineBase64";
}

export function definition(parts: Record<string, string>): { parts: Part[] } {
  return {
    parts: Object.keys(parts)
      .sort()
      .map((path) => ({ path, payload: parts[path]!, payloadType: "InlineBase64" as const })),
  };
}

function isServiceUrl(url: string): boolean {
  try {
    const u = new URL(url);
    return u.protocol === "https:" && (u.hostname === "api.fabric.microsoft.com" || u.hostname === "api.powerbi.com" || u.hostname.endsWith(".analysis.windows.net"));
  } catch {
    return false;
  }
}

function host(url: string): string {
  try {
    return new URL(url).hostname;
  } catch {
    return "(not a URL)";
  }
}

/** Logs the host a PBIGEN132 was about, so a missing egress host is visible in the service log. */
function unreachable(subject: string, message: string, url: string, detail = ""): FabricError {
  console.error("PBIGEN132 " + host(url) + urlPath(url) + ": " + message + (detail ? " (" + redactor.redact(detail) + ")" : ""));
  return new FabricError("PBIGEN132", subject, message, redactor.redact(detail));
}

const OPERATION_ID = /^[0-9A-Za-z-]{8,64}$/;

/**
 * Seconds before each poll of a long-running operation. Fabric's Retry-After is advice (often 20s)
 * while most operations finish in a few seconds, so polls start sooner; a 429 is always honoured.
 */
const BACKOFF = [1, 1, 2, 3, 5];

function urlPath(url: string): string {
  try {
    return new URL(url).pathname;
  } catch {
    return url;
  }
}

function parse(response: HttpResponse): unknown {
  try {
    return response.text ? JSON.parse(response.text) : null;
  } catch {
    return null;
  }
}

function serviceMessage(response: HttpResponse): string {
  const data = parse(response) as Record<string, unknown> | null;
  const error = data?.error as Record<string, unknown> | string | undefined;
  const text =
    typeof error === "object" && error
      ? String(error.message ?? "")
      : String(error ?? data?.message ?? response.text.slice(0, 300));
  return redactor.redact(text);
}

type Obj = Record<string, unknown>;

export interface ClientOptions {
  transport?: Transport;
  sleep?: (seconds: number) => Promise<void>;
  timeoutSeconds?: number;
  pollSeconds?: number;
  /** Caches the workspace and connection lists; `fresh` reloads and replaces the entry. */
  cache?: <T>(key: string, load: () => Promise<T>, fresh: boolean) => Promise<T>;
}

export class FabricClient {
  private readonly transport: Transport;
  private readonly sleep: (seconds: number) => Promise<void>;
  private readonly timeoutSeconds: number;
  private readonly pollSeconds: number;
  private readonly cache: NonNullable<ClientOptions["cache"]>;
  private readonly caching: boolean;

  constructor(private readonly tokens: TokenProvider, options: ClientOptions = {}) {
    this.transport = options.transport ?? fetchTransport;
    this.sleep = options.sleep ?? ((s) => new Promise((r) => setTimeout(r, s * 1000)));
    this.timeoutSeconds = options.timeoutSeconds ?? 1800;
    this.pollSeconds = options.pollSeconds ?? 5;
    this.cache = options.cache ?? ((_key, load) => load());
    this.caching = options.cache !== undefined;
  }

  private delay(attempt: number, retryAfter: string | undefined, busy = false): number {
    const advised = Number(retryAfter);
    const step = Math.min(BACKOFF[Math.min(attempt, BACKOFF.length - 1)]!, this.pollSeconds);
    if (busy) return Number.isFinite(advised) && advised > 0 ? advised : this.pollSeconds;
    return Number.isFinite(advised) && advised > 0 ? Math.min(advised, step) : step;
  }

  async request(
    method: string,
    url: string,
    opts: { audience?: Audience; body?: unknown; code?: string; subject?: string; allowBusy?: boolean } = {},
  ): Promise<HttpResponse> {
    const code = opts.code ?? "PBIGEN132";
    const subject = opts.subject || urlPath(url);
    const token = await this.tokens(opts.audience ?? "fabric");
    redactor.add(token);
    const headers: Record<string, string> = { authorization: "Bearer " + token };
    let data: string | undefined;
    if (opts.body !== undefined) {
      headers["content-type"] = "application/json";
      data = JSON.stringify(opts.body);
    }
    let response: HttpResponse;
    try {
      response = await this.transport(method, url, headers, data);
    } catch (error) {
      const cause = (error as { cause?: { code?: string; message?: string } }).cause;
      const detail = String(error) + (cause ? " (" + (cause.code ?? cause.message ?? "") + ")" : "");
      throw unreachable(subject, method + " could not reach the service", url, detail);
    }
    if (response.status === 429 && opts.allowBusy) return response;
    if (response.status === 401 || response.status === 403) {
      throw new FabricError("PBIGEN136", subject, method + " was refused (HTTP " + response.status + ")", serviceMessage(response));
    }
    if (response.status >= 400) {
      throw new FabricError(code, subject, method + " failed (HTTP " + response.status + ")", serviceMessage(response));
    }
    return response;
  }

  async longRunning(
    method: string,
    url: string,
    opts: { body?: unknown; code?: string; subject?: string } = {},
  ): Promise<unknown> {
    const code = opts.code ?? "PBIGEN132";
    const subject = opts.subject || urlPath(url);
    let response = await this.request(method, url, opts);
    if (response.status !== 202) return parse(response);
    // Fabric's Location can name a regional back end (wabi-<region>-redirect...) that the egress
    // rule would have to allow too; the operation id reaches the same state through the documented
    // host, as the CLI does.
    const operation = response.headers["x-ms-operation-id"] ?? "";
    const location = OPERATION_ID.test(operation) ? FABRIC_API + "/operations/" + operation : response.headers["location"];
    if (!location) throw unreachable(subject, "the service accepted the request but gave no operation to follow", url);
    if (!isServiceUrl(location)) {
      throw unreachable(subject, "the service pointed at an operation outside the Fabric/Power BI APIs; it was not followed", location);
    }
    let waited = 0;
    let busy = false;
    for (let attempt = 0; ; attempt++) {
      const delay = this.delay(attempt, response.headers["retry-after"], busy);
      if (waited + delay > this.timeoutSeconds) {
        throw unreachable(subject, "the operation did not finish within " + this.timeoutSeconds + "s", location);
      }
      await this.sleep(delay);
      waited += delay;
      response = await this.request("GET", location, { subject, allowBusy: true });
      busy = response.status === 429;
      if (busy) continue;
      const state = (parse(response) ?? {}) as Obj;
      const status = String(state.status ?? "");
      if (status === "Succeeded") break;
      if (status === "Failed" || status === "Cancelled") {
        const err = state.error as Obj | string | undefined;
        const message = typeof err === "object" && err ? String(err.message ?? "") : String(err ?? JSON.stringify(state));
        throw new FabricError(code, subject, "the operation " + status.toLowerCase(), redactor.redact(message));
      }
    }
    const header = response.headers["location"];
    const result = header && isServiceUrl(header) ? header : location.replace(/\/+$/, "") + "/result";
    try {
      return parse(await this.request("GET", result, { subject }));
    } catch (error) {
      if (error instanceof FabricError && error.detail.includes("has no result")) return null;
      throw error;
    }
  }

  async paged(url: string): Promise<Obj[]> {
    const items: Obj[] = [];
    let next: string | undefined = url;
    while (next) {
      const payload = (parse(await this.request("GET", next)) ?? {}) as Obj;
      items.push(...((payload.value as Obj[] | undefined) ?? []));
      next = typeof payload.continuationUri === "string" ? payload.continuationUri : undefined;
    }
    return items;
  }

  async workspaces(fresh = false): Promise<Obj[]> {
    return this.cache("workspaces", () => this.paged(FABRIC_API + "/workspaces"), fresh);
  }

  /** Looks `pick` up in a cached list, reloading once when the cached list has no single match. */
  private async lookup(list: (fresh: boolean) => Promise<Obj[]>, pick: (o: Obj) => boolean): Promise<Obj[]> {
    const matches = (await list(false)).filter(pick);
    return matches.length === 1 || !this.caching ? matches : (await list(true)).filter(pick);
  }

  async workspace(name: string): Promise<Obj> {
    const matches = await this.lookup((f) => this.workspaces(f), (w) => String(w.displayName ?? "").toLowerCase() === name.toLowerCase());
    if (matches.length !== 1) {
      throw new FabricError("PBIGEN130", name, "expected one workspace named '" + name + "' visible to this identity, found " + matches.length);
    }
    const ws = matches[0]!;
    if (!ws.capacityId) throw new FabricError("PBIGEN131", name, "the workspace is not on a capacity");
    return ws;
  }

  async items(workspaceId: string, kind: "semanticModels" | "reports", name: string): Promise<Obj | null> {
    const matches = (await this.paged(FABRIC_API + "/workspaces/" + workspaceId + "/" + kind)).filter((m) => m.displayName === name);
    if (matches.length > 1) throw new FabricError("PBIGEN132", name, matches.length + " items share this name");
    return matches[0] ?? null;
  }

  /** Every semantic model in the workspace. */
  semanticModels(workspaceId: string): Promise<Obj[]> {
    return this.paged(FABRIC_API + "/workspaces/" + encodeURIComponent(workspaceId) + "/semanticModels");
  }

  semanticModel(workspaceId: string, name: string): Promise<Obj | null> {
    return this.items(workspaceId, "semanticModels", name);
  }

  async getDefinition(workspaceId: string, modelId: string, kind = "semanticModels"): Promise<Record<string, string>> {
    const url = FABRIC_API + "/workspaces/" + workspaceId + "/" + kind + "/" + modelId + "/getDefinition" + (kind === "semanticModels" ? "?format=TMDL" : "");
    const result = ((await this.longRunning("POST", url, { subject: modelId })) ?? {}) as Obj;
    const parts = ((result.definition as Obj | undefined)?.parts as Obj[] | undefined) ?? [];
    const out: Record<string, string> = {};
    for (const p of parts) out[String(p.path)] = String(p.payload ?? "");
    return out;
  }

  async updateDefinition(workspaceId: string, itemId: string, name: string, parts: Record<string, string>, kind = "semanticModels"): Promise<void> {
    const url = FABRIC_API + "/workspaces/" + workspaceId + "/" + kind + "/" + itemId + "/updateDefinition";
    await this.longRunning("POST", url, { body: { definition: definition(parts) }, code: "PBIGEN133", subject: name });
  }

  async create(workspaceId: string, name: string, parts: Record<string, string>, kind = "semanticModels"): Promise<void> {
    await this.longRunning("POST", FABRIC_API + "/workspaces/" + workspaceId + "/" + kind, {
      body: { displayName: name, definition: definition(parts) },
      code: "PBIGEN133",
      subject: name,
    });
  }

  async connections(fresh = false): Promise<Obj[]> {
    return this.cache("connections", () => this.paged(FABRIC_API + "/connections"), fresh);
  }

  async snowflakeConnection(server: string, warehouse: string): Promise<Obj> {
    const expected = (server + ";" + warehouse).toLowerCase();
    const matches = await this.lookup((f) => this.connections(f), (c) => {
      const d = (c.connectionDetails ?? {}) as Obj;
      return c.connectivityType === "ShareableCloud" && d.type === "Snowflake" && String(d.path ?? "").toLowerCase() === expected;
    });
    if (matches.length !== 1) {
      throw new FabricError("PBIGEN134", server + ";" + warehouse, "expected one Fabric Snowflake cloud connection for this server and warehouse visible to this identity, found " + matches.length);
    }
    return matches[0]!;
  }

  async connection(id: string): Promise<Obj> {
    const matches = await this.lookup((f) => this.connections(f), (c) => String(c.id ?? "").toLowerCase() === id.toLowerCase());
    if (matches.length !== 1) throw new FabricError("PBIGEN134", id, "no Fabric connection with this id is visible to this identity");
    return matches[0]!;
  }

  async bind(workspaceId: string, modelId: string, connection: Obj): Promise<void> {
    const base = POWERBI_API + "/groups/" + workspaceId + "/datasets/" + modelId;
    const subject = String(connection.displayName ?? connection.id);
    await this.request("POST", base + "/Default.TakeOver", { audience: "powerbi", code: "PBIGEN135", subject });
    await this.request("POST", base + "/Default.BindToGateway", {
      audience: "powerbi",
      body: { gatewayObjectId: connection.gatewayId, datasourceObjectIds: [connection.id] },
      code: "PBIGEN135",
      subject,
    });
  }

  async refresh(workspaceId: string, modelId: string, name: string): Promise<void> {
    const url = POWERBI_API + "/groups/" + workspaceId + "/datasets/" + modelId + "/refreshes";
    await this.request("POST", url, { audience: "powerbi", body: { notifyOption: "NoNotification" }, code: "PBIGEN137", subject: name });
    let waited = 0;
    for (;;) {
      if (waited + this.pollSeconds > this.timeoutSeconds) {
        throw new FabricError("PBIGEN137", name, "the refresh did not finish within " + this.timeoutSeconds + "s");
      }
      await this.sleep(this.pollSeconds);
      waited += this.pollSeconds;
      const latest = (((parse(await this.request("GET", url + "?$top=1", { audience: "powerbi", code: "PBIGEN137", subject: name })) ?? {}) as Obj).value ?? []) as Obj[];
      const status = latest[0] ? String(latest[0].status ?? "") : "";
      if (status === "Completed") return;
      if (["Failed", "Cancelled", "Disabled"].includes(status)) {
        throw new FabricError("PBIGEN137", name, "the refresh ended " + status, redactor.redact(String(latest[0]!.serviceExceptionJson ?? "")));
      }
    }
  }
}
