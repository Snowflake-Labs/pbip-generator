// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from "node:fs";
import { runHealth } from "./health";
import { loadConfig } from "./config";
import { e2eHook } from "./e2e";
import { toResponse } from "./errors";
import { cached } from "./serverCache";
import { callerScope, clientFor } from "./snowflake";
import { exportView, listViews, listWarehouses, previewView } from "./service";
import { parseOverrides } from "./overlay";
import { parseExpiry, parseMode, parseViewFqn } from "./validate";

/** Account-wide SHOW results change rarely; a minute's staleness saves a round trip on every page. */
const LIST_TTL_MS = 60_000;

async function body(request: Request): Promise<Record<string, unknown>> {
  try {
    const parsed: unknown = await request.json();
    return typeof parsed === "object" && parsed !== null ? (parsed as Record<string, unknown>) : {};
  } catch {
    return {};
  }
}

export async function handleViews(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const load = async () => listViews(await clientFor(request, config));
    const scope = callerScope(request, config);
    return Response.json({ views: await (scope ? cached("views:" + scope, LIST_TTL_MS, load) : load()) });
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleWarehouses(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const load = async () => listWarehouses(await clientFor(request, config));
    const scope = callerScope(request, config);
    return Response.json(await (scope ? cached("warehouses:" + scope, LIST_TTL_MS, load) : load()));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handlePreview(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const input = await body(request);
    const fqn = parseViewFqn(input.view);
    const mode = parseMode(input.mode);
    const overlay = parseOverrides(input.overrides);
    return Response.json(await previewView(await clientFor(request, config), config.schema, fqn, mode, overlay));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleExport(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const input = await body(request);
    const fqn = parseViewFqn(input.view);
    const mode = parseMode(input.mode);
    const expiry = parseExpiry(input.expirationSeconds);
    const overlay = parseOverrides(input.overrides);
    return Response.json(await exportView(await clientFor(request, config), config.schema, fqn, mode, expiry, overlay));
  } catch (error) {
    return toResponse(error);
  }
}

export async function handleHealth(request: Request): Promise<Response> {
  try {
    const config = loadConfig();
    const checks = await runHealth({
      env: process.env,
      client: () => clientFor(request, config),
      fetcher: e2eHook()?.fetcher ?? fetch,
      read: (path) => readFileSync(path, "utf8"),
    });
    return Response.json({ ok: checks.every((c) => c.status !== "fail"), checks });
  } catch (error) {
    return toResponse(error);
  }
}
