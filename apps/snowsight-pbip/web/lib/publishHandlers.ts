// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { SESSION_COOKIE, loadAuthConfig, userTokensFrom, type AuthConfig } from "./auth";
import { loadConfig } from "./config";
import { e2eHook } from "./e2e";
import { AppError, toResponse } from "./errors";
import { FabricClient, fetchTransport, type ClientOptions } from "./fabric/client";
import { userToken, type UserTokens } from "./fabric/device";
import { loadSpConfig, servicePrincipalToken, type Audience } from "./fabric/tokens";
import { getJob, jobResult, startJob } from "./jobs";
import { APPLY_STAGES, PLAN_STAGES, applyPublish, importedTables, planPublish, type PlanInput, type Planned } from "./publish";
import { checkCsrf, seal, setCookie } from "./session";
import { cached, invalidateServer, scopeKey } from "./serverCache";
import { clientFor, type SnowflakeClient } from "./snowflake";
import { parseOverrides } from "./overlay";
import { parseMode, parseViewFqn } from "./validate";

let fabricOptions: ClientOptions = {};
/** Tests inject a recorded transport and a no-op sleep here. */
export function setFabricOptions(options: ClientOptions): void {
  fabricOptions = options;
}

interface Identity {
  client: FabricClient;
  /** A rotated session cookie to send back, when a refresh happened. */
  cookie: () => string | null;
  /** Who this identity is, for cache keys; never holds a credential. */
  scope: string;
}

/** Fabric workspace and item lists change rarely; cached per Fabric identity so repeat visits make no Fabric calls. */
const FABRIC_LIST_TTL_MS = 5 * 60_000;

function listCache(scope: string): NonNullable<ClientOptions["cache"]> {
  return (key, load, fresh) => {
    const full = "fabric:" + scope + ":" + key;
    if (fresh) invalidateServer(full);
    return cached(full, FABRIC_LIST_TTL_MS, load);
  };
}

function identityFor(request: Request, auth: AuthConfig): Identity {
  const hook = e2eHook();
  if (hook) {
    return { client: new FabricClient(async () => "e2e-token", { transport: hook.transport, sleep: async () => undefined, cache: listCache("e2e") }), cookie: () => null, scope: "e2e" };
  }
  const user = auth.modes.has("device") ? userTokensFrom(request, auth) : null;
  if (user && auth.tenantId && auth.clientId) {
    let current: UserTokens = user;
    let rotated = false;
    const tenantId = auth.tenantId;
    const clientId = auth.clientId;
    const scope = "user:" + scopeKey(user.refreshToken);
    const client = new FabricClient(async (audience: Audience) => {
      const got = await userToken(fetch, tenantId, clientId, current, audience);
      if (got.tokens !== current) {
        current = got.tokens;
        rotated = true;
      }
      return got.token;
    }, { transport: fetchTransport, cache: listCache(scope), ...fabricOptions });
    return {
      client,
      cookie: () => (rotated ? setCookie(SESSION_COOKIE, seal(current, auth.sessionKey), 8 * 3600) : null),
      scope,
    };
  }
  if (!auth.modes.has("sp")) throw new AppError(401, "PBIGEN136", "Sign in with your Microsoft account to continue.");
  const sp = loadSpConfig();
  const scope = "sp:" + sp.tenantId + "/" + sp.clientId;
  return {
    client: new FabricClient((audience) => servicePrincipalToken(audience, sp, fetch), { transport: fetchTransport, cache: listCache(scope), ...fabricOptions }),
    cookie: () => null,
    scope,
  };
}

async function readBody(request: Request): Promise<Record<string, unknown>> {
  try {
    const parsed: unknown = await request.json();
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

function withCookie(response: Response, identity: Identity): Response {
  const cookie = identity.cookie();
  if (cookie) response.headers.append("set-cookie", cookie);
  return response;
}

function text(value: unknown, field: string, required = true): string {
  if (typeof value !== "string" || value.length > 256 || (required && !value.trim())) {
    if (!required && value === undefined) return "";
    throw new AppError(400, "BAD_REQUEST", field + " is required.");
  }
  return value.trim();
}

function planInput(input: Record<string, unknown>): PlanInput {
  const view = parseViewFqn(input.view);
  return {
    view,
    workspace: text(input.workspace, "workspace"),
    modelName: text(input.modelName, "modelName", false) || view.split(".").pop()!,
    mode: parseMode(input.mode),
    config: parseOverrides(input.overrides),
    keepOrphans: input.keepOrphans === true,
    respectEdits: input.respectEdits === true,
  };
}

export async function handleWorkspaces(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    const identity = identityFor(request, auth);
    const all = await identity.client.workspaces(true);
    const list = all.filter((w) => w.capacityId).map((w) => ({ id: String(w.id), name: String(w.displayName) }));
    return withCookie(Response.json({ workspaces: list }), identity);
  } catch (error) {
    return toResponse(error);
  }
}

const GUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The semantic models in one workspace, for choosing a sync job's target. */
export async function handleModels(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    const workspaceId = new URL(request.url).searchParams.get("workspaceId") ?? "";
    if (!GUID.test(workspaceId)) throw new AppError(400, "BAD_REQUEST", "workspaceId must be a workspace GUID.");
    const identity = identityFor(request, auth);
    const all = await identity.client.semanticModels(workspaceId);
    const list = all
      .map((m) => ({ id: String(m.id ?? ""), name: String(m.displayName ?? m.id ?? "") }))
      .filter((m) => m.id)
      .sort((a, b) => a.name.localeCompare(b.name));
    return withCookie(Response.json({ models: list }), identity);
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleConnections(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    const identity = identityFor(request, auth);
    const all = await identity.client.connections(true);
    const list = all
      .filter((c) => c.connectivityType === "ShareableCloud" && ((c.connectionDetails ?? {}) as Record<string, unknown>).type === "Snowflake")
      .map((c) => ({ id: String(c.id), name: String(c.displayName ?? c.id), path: String(((c.connectionDetails ?? {}) as Record<string, unknown>).path ?? "") }));
    return withCookie(Response.json({ connections: list }), identity);
  } catch (error) {
    return toResponse(error);
  }
}

/** How long a plan stays good enough for its apply to reuse instead of planning again. */
const PLAN_REUSE_MS = 10 * 60_000;

interface PlanJob {
  planned: Planned;
  key: string;
  at: number;
}

function planKey(input: PlanInput): string {
  return JSON.stringify([input.view, input.workspace, input.modelName, input.mode, input.config ?? null, input.keepOrphans, input.respectEdits]);
}

/** Starts a plan as a job (see `handleJobStatus`); the stages show what is taking the time. */
export async function handlePublishPlan(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    checkCsrf(request);
    const config = loadConfig();
    const identity = identityFor(request, auth);
    const input = planInput(await readBody(request));
    const sf = await clientFor(request, config);
    const jobId = startJob<PlanJob>(
      identity.scope,
      "plan",
      identity.cookie,
      PLAN_STAGES,
      async (tracker) => ({ planned: await planPublish(sf, identity.client, config.schema, input, tracker), key: planKey(input), at: Date.now() }),
      ({ planned: { plan, record, modelId } }) => {
        const imported = importedTables(plan, input.mode);
        return {
          name: plan.name,
          created: plan.created,
          aborted: plan.aborted,
          diagnostics: plan.diagnostics,
          partitions: plan.partitions,
          files: Object.keys(plan.parts).sort(),
          existingModelId: modelId,
          recordVersion: record.version,
          tableModes: plan.table_modes ?? {},
          refreshTables: imported,
          needsRefresh: imported.length > 0,
        };
      },
    );
    return withCookie(Response.json({ jobId }, { status: 202 }), identity);
  } catch (error) {
    return toResponse(error);
  }
}

/**
 * Starts a publish as a job. Given `planJobId`, a recent plan for the same input is reused rather than
 * made again, unless the caller asked to stop on service-side edits (those must be checked now).
 */
export async function handlePublishApply(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    checkCsrf(request);
    const config = loadConfig();
    const identity = identityFor(request, auth);
    const body = await readBody(request);
    const input = {
      ...planInput(body),
      bind: body.bind !== false,
      refresh: body.refresh !== false,
      publishReport: body.publishReport !== false,
      connectionId: typeof body.connectionId === "string" && body.connectionId ? body.connectionId : undefined,
    };
    const prior = typeof body.planJobId === "string" ? jobResult<PlanJob>(body.planJobId, identity.scope, "plan") : null;
    const reuse = prior && !input.respectEdits && prior.key === planKey(input) && Date.now() - prior.at < PLAN_REUSE_MS ? prior.planned : undefined;
    const sf = await clientFor(request, config);
    const jobId = startJob(identity.scope, "apply", identity.cookie, APPLY_STAGES, (tracker) =>
      applyPublish(sf, identity.client, config.schema, input, tracker, reuse));
    return withCookie(Response.json({ jobId }, { status: 202 }), identity);
  } catch (error) {
    return toResponse(error);
  }
}

/** The state and stages of a plan or publish job; polled by the wizard. */
export async function handleJobStatus(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    const id = new URL(request.url).searchParams.get("id") ?? "";
    const identity = identityFor(request, auth);
    const { view, cookie } = getJob(id, identity.scope);
    const response = Response.json(view);
    const rotated = cookie() ?? identity.cookie();
    if (rotated) response.headers.append("set-cookie", rotated);
    return response;
  } catch (error) {
    return toResponse(error);
  }
}

const FABRIC_PORTAL = "https://app.powerbi.com";

type HistoryRecord = { workspace: string; item: string; type: string; version: number; publishedAt: unknown; publishedBy: unknown };

/** The link key for a record; the page joins links onto rows with the same key. */
export function linkKey(r: { workspace: string; item: string; type: string }): string {
  return r.workspace + "/" + r.item + "/" + r.type;
}

/**
 * Best effort: links appear only when the caller has a Fabric identity; the history itself never depends on it.
 * Only the (workspace, kind) lists the records need are fetched, all at once.
 */
async function itemLinks(identity: Identity, records: { workspace: string; item: string; type: string }[]): Promise<Record<string, string>> {
  const links: Record<string, string> = {};
  try {
    const listed = await identity.client.workspaces();
    const workspaces = new Map(listed.map((w) => [String(w.displayName).toLowerCase(), String(w.id)]));
    const kindOf = (type: string) => (type === "Report" ? "reports" : "semanticModels");
    const wanted = new Set<string>();
    for (const r of records) {
      const wsId = workspaces.get(r.workspace.toLowerCase());
      if (wsId) wanted.add(wsId + "/" + kindOf(r.type));
    }
    const lists = new Map(await Promise.all([...wanted].map(async (key) => {
      const items = await cached("fabric:" + identity.scope + ":items:" + key, FABRIC_LIST_TTL_MS, () =>
        identity.client.paged("https://api.fabric.microsoft.com/v1/workspaces/" + key));
      return [key, new Map(items.map((i) => [String(i.displayName), String(i.id)]))] as const;
    })));
    for (const r of records) {
      const wsId = workspaces.get(r.workspace.toLowerCase());
      const kind = kindOf(r.type);
      const id = wsId && lists.get(wsId + "/" + kind)?.get(r.item);
      if (id) {
        links[linkKey(r)] = FABRIC_PORTAL + "/groups/" + wsId + (kind === "reports" ? "/reports/" + id : "/datasets/" + id + "/details");
      }
    }
  } catch {
    return links;
  }
  return links;
}

async function historyRecords(request: Request, sf: SnowflakeClient, schema: string): Promise<HistoryRecord[]> {
  const url = new URL(request.url);
  const workspace = url.searchParams.get("workspace") || null;
  const by = url.searchParams.get("publishedBy") || null;
  const rows = await sf.query(
    "SELECT WORKSPACE, ITEM_NAME, ITEM_TYPE, VERSION, PUBLISHED_AT, PUBLISHED_BY FROM " + schema +
      ".PBIPGEN_PUBLISH_RECORDS WHERE (? IS NULL OR WORKSPACE = ?) AND (? IS NULL OR PUBLISHED_BY = ?) " +
      "ORDER BY PUBLISHED_AT DESC LIMIT 200",
    [workspace, workspace, by, by],
  );
  return rows.map((r) => ({
    workspace: String(r["WORKSPACE"]), item: String(r["ITEM_NAME"]), type: String(r["ITEM_TYPE"]),
    version: Number(r["VERSION"]), publishedAt: r["PUBLISHED_AT"], publishedBy: r["PUBLISHED_BY"],
  }));
}

/** The publish records only, with no Fabric calls, so the page can show them at once. */
export async function handleHistory(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const sf = await clientFor(request, config);
    return Response.json({ records: await historyRecords(request, sf, config.schema) });
  } catch (error) {
    return toResponse(error);
  }
}

/** Fabric portal links for the same records as `handleHistory`, keyed by `linkKey`. Empty without a Fabric identity. */
export async function handleHistoryLinks(request: Request, auth = loadAuthConfig()): Promise<Response> {
  try {
    const config = loadConfig();
    const sf = await clientFor(request, config);
    const records = await historyRecords(request, sf, config.schema);
    let identity: Identity;
    try {
      identity = identityFor(request, auth);
    } catch {
      return Response.json({ links: {} });
    }
    return withCookie(Response.json({ links: await itemLinks(identity, records) }), identity);
  } catch (error) {
    return toResponse(error);
  }
}
