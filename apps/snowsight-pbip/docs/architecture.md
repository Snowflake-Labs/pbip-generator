<!--
Copyright 2026 Snowflake Inc.
SPDX-License-Identifier: Apache-2.0
-->

# PBIP Studio architecture

How the app in `apps/snowsight-pbip/` is built: a Next.js app on Snowflake App Runtime (SAR) managed
compute that calls the pbipgen stored procedures as the signed-in user, and talks to Fabric itself.
Deploy steps are in the [README](../README.md#deploy); failures in
[troubleshooting.md](../../../docs/troubleshooting.md).

## Why SAR, not Streamlit in Snowflake

- **UI.** The publish wizard, the republish diff, the model diagram and the history table are product
  UI; React gives control over layout, state and accessibility that Streamlit widgets do not.
- **Egress belongs to the app.** `web/app.yml` declares the app's own `secrets` and
  `external_access_integrations`, so Microsoft egress and the Entra secret never sit on an
  export procedure.
- **Caller's rights.** SAR passes the signed-in user's token in a request header; the app combines it
  with the service's session token, so every query runs as the viewer.
- **Deploy.** A checked-in `app.yml` plus `snow app deploy` (snowflake-cli 3.34+), wrapped by
  `scripts/deploy.py`.

Cost: SAR is not available on trial accounts or in government regions, and those accounts are out of
scope (there is no Streamlit fallback). An idle managed compute pool costs money.

## Compute in Snowflake, transport in the app

```text
 browser ── Snowflake sign-in ──► SAR app (Next.js, managed compute)
                                   │
        UI pages ◄── route handlers (web/app/api, server only)
                                   │
          ┌────────────────────────┴─────────────────────────────┐
          │ caller's-rights session                               │ egress (PBIPGEN_FABRIC)
          ▼                                                       ▼
  SHOW SEMANTIC VIEWS                                     login.microsoftonline.com
  PREVIEW_* / EXPORT_* / PLAN_* / REHASH_*                api.fabric.microsoft.com
  PBIPGEN_PUBLISH_RECORDS (read, versioned write)         api.powerbi.com
  sync procedures (sql/sync.sql)                          *.analysis.windows.net (LRO polls)
```

- **Compute stays in Python, inside Snowflake.** Model building, merge with the service's current
  definition (`merge_trees`, ownership, rehash) and the diff run in `PLAN_FABRIC_PUBLISH`
  ([`pbipgen/sproc/handler.py`](../../../pbipgen/sproc/handler.py)). It has no network access and
  no secret: a pure function of its inputs.
- **Transport lives in the app** (`web/lib/fabric/`). It gets tokens, reads the existing definition,
  sends it to the plan, uploads the returned parts, binds and optionally refreshes.

Why split: a per-user Entra token cannot be passed to a procedure safely. Procedure arguments appear
in query history, and a procedure's `SECRETS` binding is fixed at creation, so it cannot pick the
caller's secret. The procedure gets only non-secret service state (the existing definition, the
ownership record). The cost is a second implementation of the Fabric HTTP calls; the TypeScript and
Python clients replay one shared recorded exchange and must send identical requests.

## Procedures the app calls

All from [`sql/install.sql`](../../../sql/install.sql), all `EXECUTE AS CALLER`, in the schema named
by `PBIPGEN_DATABASE` / `PBIPGEN_SCHEMA` in `app.yml`.

| procedure | used for |
| --- | --- |
| `PREVIEW_PBIP_FROM_SEMANTIC_VIEW(VIEW_FQN, MODE, CONFIG)` | model summary (tables, relationships) and the `PBIGEN###` diagnostics |
| `EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(VIEW_FQN, MODE, EXPIRATION_SECONDS, CONFIG)` | download: the zip goes to the `PBIPGEN_EXPORTS` stage; the browser follows the presigned URL |
| `PLAN_FABRIC_PUBLISH(VIEW_FQN, WORKSPACE, SERVICE_DEFINITION, RECORD, MODEL_NAME, MODE, KEEP_ORPHANS, RESPECT_EDITS, CONFIG)` | publish and republish: parts to upload, report scaffold, diff, diagnostics |
| `REHASH_FABRIC_RECORD(MANIFEST, PUBLISHED_DEFINITION, MODEL_NAME)` | the ownership manifest from the definition read back after upload |

The Sync pages call the procedures in [`sql/sync.sql`](../../../sql/sync.sql) (`PLAN_SYNC_JOB`,
`RUN_SYNC_JOB`, `SAVE_SYNC_JOB`, `SET_SYNC_STATE`, `ROLLBACK_SYNC_JOB`, `APPLY_SV_REVIEW`,
`MIGRATE_PUBLISH_RECORDS`); some of those run as owner and check the caller's role first. See
[sync.md](../../../docs/sync.md).

Publish records go to `PBIPGEN_PUBLISH_RECORDS` as the caller, with an optimistic `VERSION` check: a
second concurrent publish of the same model fails with "Plan again" instead of silently winning.
`PUBLISHED_BY` is `CURRENT_USER()`, never a request field.

## Fabric authentication

Tenant and client IDs come from `PBIPGEN_TENANT_ID` / `PBIPGEN_CLIENT_ID` in `app.yml`, else the
`FABRIC_TENANT_ID` / `FABRIC_CLIENT_ID` secrets. `PBIPGEN_AUTH_MODES` (default `sp,device`) lets an
admin turn either mode off; the wizard disables a mode that is off or not configured and says why.

- **Service principal.** The client secret `FABRIC_SP` is mounted at `/secrets/FABRIC_SP/`. The server
  gets client-credentials tokens per audience (Fabric, Power BI) and caches them in memory until near
  expiry.
- **Device sign-in ("as me").** The server requests a device code from Entra, the UI shows it, and the
  server polls while the user signs in. Tokens go into an `HttpOnly; Secure; SameSite=Strict` cookie
  sealed with AES-256-GCM under `SESSION_KEY` (16+ characters; 32 recommended), so the app stays
  stateless. Nothing is written to a table. The Entra app must allow public client flows.

Refreshes run as the Fabric connection's credential under either mode, so the caller's role is never
embedded in the generated M query.

## Security and permissions

- **Visibility is Snowflake's.** Every query runs as the caller, with bound parameters, under the
  caller's default role and the `CALLER` grants the service owner role holds. There is no shared
  Snowflake credential and no allow-list to keep in sync.
- **Roles.** [`sql/bootstrap.sql`](../sql/bootstrap.sql), rendered by `scripts/setup.py bootstrap`:
  the service owner role owns the database, schema, procedures, secrets and service; the model
  role only uses them. `scripts/setup.py all` runs every stage in order, each as its own role.
- **Grants.** [`sql/grants.sql`](../sql/grants.sql), rendered by `scripts/setup.py grants`: `USAGE`
  on the install database and schema, the four procedures and `READ, WRITE` on the export stage for the model role; `CALLER` grants on
  the install database, its procedures, tables and stage, and on each semantic-view database, for the
  service owner role. A missing caller grant gives zero rows, not an error.
- **Egress.** [`sql/egress.sql`](../sql/egress.sql): one network rule with exact hosts
  (`login.microsoftonline.com`, `api.fabric.microsoft.com`, `api.powerbi.com`, plus a regional
  `--extra-host` if needed) and the `PBIPGEN_FABRIC` integration, attached to the app only. The
  export procedures keep zero egress; the browser fetches the zip straight from the presigned URL.
- **Tokens.** Server-side only; the browser holds only the sealed cookie. Never passed to a procedure.
  Logs and errors are redacted, and the Fabric client refuses long-running-operation URLs off the
  service hosts.
- **CSRF.** State-changing routes require the `x-pbipgen-csrf` header and a same-origin `Origin`.

## Layout

```text
apps/snowsight-pbip/
  web/app.yml         SAR manifest (deploy from web/)
  web/app/            pages and API route handlers
  web/lib/            Snowflake connector, handlers, auth, session cookie
  web/lib/fabric/     Fabric client, service-principal tokens, device sign-in
  web/e2e/            offline Playwright tests against in-memory fakes
  web/e2e-live/       opt-in tests against a real account and workspace
  sql/                bootstrap.sql, grants.sql, egress.sql (templates)
  scripts/            setup.py (render or apply SQL, secrets), deploy.py (deploy + diagnose, logs)
pbipgen/sproc/        procedure handlers (handler.py, sync_handler.py)
```

## Future

Not built:

- **Publish procedures in Snowflake.** A `PUBLISH_PBIP_FROM_SEMANTIC_VIEW` procedure that publishes
  in one `CALL` with a service-principal secret, or a split owner's-rights `PUBLISH_STAGED_PBIP`
  that publishes a project the caller's-rights export staged. `RUN_SYNC_JOB` already shows a
  caller's-rights procedure using the `PBIPGEN_FABRIC` integration and a secret. Per-user OAuth fits
  this form poorly (fixed `SECRETS` binding).
- **Native Snowsight integration.** **Download as Power BI project** and **Publish to Fabric** as
  actions on a semantic view: nothing to install, an auto-expiring export location, a
  platform-managed Microsoft connection with per-user sign-in, and the ownership record as metadata
  on the view.
- **Authorization-code sign-in.** The app's public URL makes a standard redirect flow possible; device
  code was chosen because it needs no redirect URI registration.
