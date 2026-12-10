// Copyright 2026 Snowflake Inc.
// SPDX-License-Identifier: Apache-2.0

import { readFileSync } from "node:fs";
import { AppError } from "./errors";
import { loadAuthConfig } from "./auth";
import { loadConfig } from "./config";
import { fabricIdFrom, loadSpConfig, servicePrincipalToken, type Fetcher } from "./fabric/tokens";
import { redactor } from "./redact";
import { listViews } from "./service";
import type { SnowflakeClient } from "./snowflake";

export type Status = "ok" | "warn" | "fail" | "skip";

export interface Check {
  id: string;
  label: string;
  status: Status;
  detail: string;
  /** What to do next. Never contains a secret value. */
  fix?: string;
}

export interface HealthDeps {
  env: Record<string, string | undefined>;
  /** Resolves the caller's client; rejects when there is no caller identity. */
  client: () => Promise<SnowflakeClient>;
  fetcher: Fetcher;
  read: (path: string) => string;
}

export const PROCEDURES = [
  "PREVIEW_PBIP_FROM_SEMANTIC_VIEW",
  "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW",
  "PLAN_FABRIC_PUBLISH",
  "REHASH_FABRIC_RECORD",
] as const;

export const EGRESS_HOSTS = ["login.microsoftonline.com", "api.fabric.microsoft.com", "api.powerbi.com"] as const;

const DOC = "docs/troubleshooting.md";
const TIMEOUT_MS = 5000;

const clean = (text: string) => redactor.redact(text);

function reason(error: unknown): string {
  if (error instanceof AppError) return error.message;
  const cause = (error as { cause?: { code?: string; message?: string } } | null)?.cause;
  const base = error instanceof Error ? error.message : String(error);
  return clean(cause ? base + " (" + (cause.code ?? cause.message ?? "") + ")" : base);
}

async function guarded(id: string, label: string, run: () => Promise<Omit<Check, "id" | "label">>): Promise<Check> {
  try {
    return { id, label, ...(await run()) };
  } catch (error) {
    return { id, label, status: "fail", detail: reason(error) };
  }
}

function present(read: (path: string) => string, path: string): boolean {
  try {
    return read(path).trim().length > 0;
  } catch {
    return false;
  }
}

export function startupSummary(env: Record<string, string | undefined> = process.env): string {
  const mounted = (dir: string, fallback: string) => present((p) => readFileSync(p, "utf8"), (env[dir] ?? fallback) + "/secret_string");
  return [
    "database=" + (env.PBIPGEN_DATABASE ?? "PBIPGEN(default)"),
    "schema=" + (env.PBIPGEN_SCHEMA ?? "EXPORTS(default)"),
    "warehouse=" + (env.SNOWFLAKE_WAREHOUSE ?? "unset"),
    "tenantId=" + Boolean(fabricIdFrom(env, "tenant")),
    "clientId=" + Boolean(fabricIdFrom(env, "client")),
    "spSecret=" + mounted("PBIPGEN_SP_SECRET_DIR", "/secrets/FABRIC_SP"),
    "sessionKey=" + mounted("PBIPGEN_SESSION_KEY_DIR", "/secrets/SESSION_KEY"),
  ].join(" ");
}

export async function runHealth(deps: HealthDeps): Promise<Check[]> {
  const { env, fetcher, read } = deps;
  const checks: Check[] = [];

  let schema = "";
  checks.push(
    await guarded("config", "App configuration", async () => {
      const config = loadConfig(env);
      schema = config.schema;
      const defaulted = !env.PBIPGEN_DATABASE || !env.PBIPGEN_SCHEMA;
      return {
        status: defaulted ? "warn" : "ok",
        detail: "Procedures are read from " + schema + (defaulted ? " (default; PBIPGEN_DATABASE / PBIPGEN_SCHEMA not set)." : "."),
        fix: defaulted ? "Set PBIPGEN_DATABASE and PBIPGEN_SCHEMA in app.yml if install.sql used other names." : undefined,
      };
    }),
  );

  let client: SnowflakeClient | undefined;
  checks.push(
    await guarded("snowflake", "Snowflake connection as the caller", async () => {
      client = await deps.client();
      const rows = await client.query("SELECT CURRENT_ROLE() AS R");
      const role = String(Object.values(rows[0] ?? {})[0] ?? "unknown");
      return { status: "ok", detail: "Connected; acting as role " + role + "." };
    }),
  );

  // Everything after the connection check is independent, so it runs at once; the list keeps this order.
  const pending: Promise<Check>[] = [];
  if (!client) {
    for (const [id, label] of [["views", "Semantic views visible"], ["objects", "Procedures and publish records"]] as const) {
      pending.push(Promise.resolve({ id, label, status: "skip", detail: "Needs the Snowflake connection." }));
    }
  } else {
    const sf = client;
    pending.push(
      guarded("views", "Semantic views visible", async () => {
        const views = await listViews(sf);
        return views.length
          ? { status: "ok", detail: views.length + " semantic view(s) visible to you." }
          : {
              status: "warn",
              detail: "SHOW SEMANTIC VIEWS returned no rows. Under restricted caller's rights that also happens when a grant is missing.",
              fix: "Grant CALLER and INHERITED CALLER privileges to the service owner role (sql/grants.sql). See " + DOC + "#no-semantic-views-found.",
            };
      }),
    );
    pending.push(
      guarded("objects", "Procedures and publish records", async () => {
        const rows = await sf.query("SHOW PROCEDURES IN SCHEMA " + schema);
        const have = new Set(rows.map((r) => String(r["name"] ?? "").toUpperCase()));
        const missing = PROCEDURES.filter((p) => !have.has(p));
        if (missing.length) {
          return {
            status: "fail",
            detail: "Not visible in " + schema + ": " + missing.join(", ") + ".",
            fix: "Install them (tools/deploy_sproc.py --kind all) and grant USAGE; with caller's rights also INHERITED CALLER USAGE ON ALL PROCEDURES. See " + DOC + "#procedures-missing.",
          };
        }
        try {
          await sf.query("SELECT 1 FROM " + schema + ".PBIPGEN_PUBLISH_RECORDS LIMIT 1");
        } catch (error) {
          return {
            status: "fail",
            detail: "Publish records table is not readable: " + reason(error),
            fix: "Grant INHERITED CALLER SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA " + schema + " to the service owner role. See " + DOC + "#publish-history-is-unavailable.",
          };
        }
        return { status: "ok", detail: "All " + PROCEDURES.length + " procedures and the publish records table are reachable." };
      }),
    );
  }

  pending.push(
    guarded("secrets", "Fabric identity configuration", async () => {
      const auth = loadAuthConfig(env);
      const sp = present(read, (env.PBIPGEN_SP_SECRET_DIR ?? "/secrets/FABRIC_SP") + "/secret_string");
      const parts = [
        "tenant id " + (auth.tenantId ? "set" : "MISSING"),
        "client id " + (auth.clientId ? "set" : "MISSING"),
        "FABRIC_SP " + (sp ? "mounted" : "not mounted"),
        "SESSION_KEY " + (auth.sessionKey && auth.sessionKey.length >= 16 ? "ok" : "missing or under 16 characters"),
      ];
      const ids = Boolean(auth.tenantId && auth.clientId);
      const anyPath = ids && (sp || (auth.sessionKey && auth.sessionKey.length >= 16));
      return {
        status: anyPath ? (sp && auth.sessionKey ? "ok" : "warn") : "fail",
        detail: parts.join("; ") + ".",
        fix: anyPath ? (sp && auth.sessionKey ? undefined : "Optional: a missing FABRIC_SP disables service-principal sign-in; a missing SESSION_KEY disables device sign-in.") : "Create the secrets and redeploy: secrets mount only at service start. See " + DOC + "#secret-changed-but-nothing-happened.",
      };
    }),
  );

  if (!client) {
    pending.push(Promise.resolve({ id: "sync", label: "Bidirectional sync", status: "skip", detail: "Needs the Snowflake connection." }));
  } else {
    const sf = client;
    pending.push(
      guarded("sync", "Bidirectional sync", async () => {
        let rows;
        try {
          rows = await sf.query("SHOW PROCEDURES LIKE 'RUN_SYNC_JOB' IN SCHEMA " + schema);
        } catch (error) {
          return { status: "skip", detail: "Could not look for the sync procedures: " + reason(error) };
        }
        if (!rows.some((r) => String(r["name"] ?? "").toUpperCase() === "RUN_SYNC_JOB")) {
          return { status: "skip", detail: "Sync is not installed (optional).", fix: "Install it with sql/sync.sql. See " + DOC + "#sync-is-not-installed." };
        }
        try {
          const [jobs, settings] = await Promise.all([
            sf.query("SELECT COUNT(*) AS N, COUNT_IF(STATUS <> 'ACTIVE') AS INACTIVE FROM " + schema + ".PBIPGEN_SYNC_JOBS"),
            sf.query("SELECT GLOBAL_PAUSED FROM " + schema + ".PBIPGEN_SYNC_SETTINGS LIMIT 1"),
          ]);
          const n = Number(jobs[0]?.["N"] ?? 0);
          const inactive = Number(jobs[0]?.["INACTIVE"] ?? 0);
          if (settings[0]?.["GLOBAL_PAUSED"] === true) {
            return { status: "warn", detail: "All sync jobs are paused (kill switch on).", fix: "Resume them from the Sync page." };
          }
          if (inactive > 0) {
            return { status: "warn", detail: inactive + " of " + n + " sync job(s) are not active.", fix: "Open the Sync page. See " + DOC + "#a-sync-job-is-failing." };
          }
          return { status: "ok", detail: n + " sync job(s), all active." };
        } catch (error) {
          return { status: "warn", detail: "Sync tables are not readable: " + reason(error), fix: "Grant the sync viewer role to this role. See " + DOC + "#sync-is-not-installed." };
        }
      }),
    );
  }

  pending.push(
    ...EGRESS_HOSTS.map((host) =>
      guarded("egress:" + host, "Egress to " + host, async () => {
        const abort = AbortSignal.timeout(TIMEOUT_MS);
        const response = await fetcher("https://" + host + "/", { method: "HEAD", signal: abort });
        return { status: "ok", detail: "Reachable (HTTP " + response.status + ")." };
      }).then((c) =>
        c.status === "fail"
          ? { ...c, fix: "Add " + host + ":443 to the egress network rule and the external access integration (sql/egress.sql), then redeploy. See " + DOC + "#pbigen132-could-not-reach-the-service." }
          : c,
      ),
    ),
  );

  pending.push(
    guarded("identity", "Service-principal token", async () => {
      let config;
      try {
        config = loadSpConfig(env, read);
      } catch (error) {
        return { status: "skip", detail: reason(error) };
      }
      const spConfig = config;
      const failures = (await Promise.all(
        (["fabric", "powerbi"] as const).map((audience) =>
          servicePrincipalToken(audience, spConfig, fetcher, Date.now).then(() => null, (error: unknown) => audience + ": " + reason(error)),
        ),
      )).filter((f): f is string => f !== null);
      if (!failures.length) return { status: "ok", detail: "Microsoft issued Fabric and Power BI tokens." };
      const stale = failures.some((f) => f.includes("invalid_client"));
      return {
        status: "fail",
        detail: failures.join(" "),
        fix: stale
          ? "The FABRIC_SP secret is stale or the app lacks API permissions. Recreate the secret, redeploy, and check the Power BI API permission. See " + DOC + "#pbigen136-invalid_client."
          : "See " + DOC + "#pbigen136-invalid_client.",
      };
    }),
  );

  checks.push(...(await Promise.all(pending)));

  return checks.map((c) => ({ ...c, detail: clean(c.detail), fix: c.fix ? clean(c.fix) : undefined }));
}
