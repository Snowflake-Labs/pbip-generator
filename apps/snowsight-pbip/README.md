# PBIP Studio (Snowflake App Runtime)

Browse semantic views, preview diagnostics, download a PBIP, and publish to Fabric.
How it is built, and why: [docs/architecture.md](docs/architecture.md).

> **Experimental.** Everything here is covered by offline tests (the Snowflake layer and the Fabric
> transport are faked; the TypeScript and Python Fabric clients replay one shared recorded exchange and
> must send identical requests). It has not been verified end to end against a live Snowflake App
> Runtime: the caller-token header name, caller grants against `DESCRIBE SEMANTIC VIEW`, device-code
> sign-in through the external access integration, the secret mount path and the `app.yml` field names
> may need adjusting on first deploy. The deploy steps below are best-effort.

## Walkthrough

The screenshots below are rendered from the app running against its offline test fakes (a sample
`DATABASE.SCHEMA.TPCH_SV` view and an in-memory Fabric workspace), so they show real UI with sample data, not a live account.

### 1. Choose a semantic view

Search the Database > Schema > Semantic view tree on the left and pick a view.

![Home page with the semantic view tree and the three-step overview](docs/screenshots/01-home.png)

### 2. Inspect the model

The Model tab draws the tables and relationships the generated PBIP will contain, with each table's storage mode.

![Model diagram showing the CUSTOMER and ORDERS tables joined by a one-to-many relationship](docs/screenshots/02-model.png)

### 3. Set storage modes

Override Import, DirectQuery or Dual per table. Mixing Import and DirectQuery across a relationship raises PBIGEN085 unless you allow limited relationships.

![Storage step with ORDERS set to Import and the PBIGEN085 error that appears until limited relationships are allowed](docs/screenshots/03-storage.png)

### 4. Review diagnostics

Every diagnostic the generator reports for the view, with its `PBIGEN###` code, subject and remedy.

![Review step listing the PBIGEN diagnostics](docs/screenshots/04-review-diagnostics.png)

### 5. Deliver

Download the PBIP as a zip, or publish it to Fabric.

![Deliver step with the Download PBIP and Publish to Fabric actions](docs/screenshots/05-deliver.png)

### 6. Publish to Fabric

Pick an identity (service principal or Microsoft sign-in, whichever the admin enabled), then a workspace.

![Publish wizard identity step](docs/screenshots/06-publish-identity.png)

![Publish wizard workspace step](docs/screenshots/07-publish-workspace.png)

The Changes step shows whether the publish creates or updates the semantic model, and for a republish a diff against the last published version.

![Publish wizard Changes step showing a new semantic model and its diagnostics](docs/screenshots/08-publish-plan.png)

![Publish wizard Done step confirming the semantic model and report were created](docs/screenshots/09-published.png)

### 7. History

Every publish is recorded with who published it, where and when.

![History page listing the publish](docs/screenshots/10-history.png)

### 8. Sync

The Sync page lists the [bidirectional sync](../../docs/sync.md) jobs with their direction, schedule, last run and open review items.

![Sync page listing a two-way job with one open review item](docs/screenshots/11-sync.png)

A job's page previews the next run's plan and holds the review queue for changes that conflict or cannot be translated.

![Sync job page with the overview, a planned run and a conflicting measure description awaiting review](docs/screenshots/12-sync-job.png)

### 9. Diagnostics

The Diagnostics page checks the app's configuration, Snowflake access, sync, egress to Microsoft and the service-principal token, with a fix for anything that fails.

![Diagnostics page with every check passing](docs/screenshots/13-diagnostics.png)

## Deploy

Needs snowflake-cli 3.34 or later (`snow app deploy`); older CLIs lack App Runtime commands. Run the
commands below from the repo root. `apps/snowsight-pbip/scripts/setup.py` prints SQL by default and
applies it only with `--apply`. It uses an existing `snow` connection (key-pair `private_key_path`
works) and switches role per stage with `--role`; it never writes a connection file.

1. Copy [`.env.example`](../../.env.example) to a git-ignored file such as `.env.deploy` and fill in
   the "PBIP Studio deployment" block: the connection, warehouse, semantic view databases, users,
   and the Fabric tenant ID, client ID and client secret. Every key can also be passed as a flag,
   and a flag wins over the file.
2. Print every stage: `uv run apps/snowsight-pbip/scripts/setup.py all --env-file .env.deploy`.
   Secret values are never printed; the secrets stage shows `'<FABRIC_SP from .env.deploy>'`
   instead. Review the output, then re-run with `--apply`. It stops at the first failing stage,
   and `--stage <name>` (repeatable) re-runs only some stages.

   | Stage | Runs as | Creates |
   | --- | --- | --- |
   | `bootstrap` | admin (`ACCOUNTADMIN`) | the owner, user and optional refresh roles; the database and schema, owned by the owner; warehouse usage; the roles granted to `--grant-to-user` |
   | `procedures` | owner (`PBIPGEN_OWNER`) | every stored procedure (`tools/deploy_sproc.py --kind all`) |
   | `network-rule` | owner | the Fabric egress network rule, in the app schema |
   | `integration` | admin | the `PBIPGEN_FABRIC` external access integration, and USAGE on it for the owner |
   | `grants` | admin | `sql/grants.sql`: USAGE for the user role, the procedure and stage grants, and CALLER grants on every `--semantic-view-db` |
   | `secrets` | owner | `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID` and `FABRIC_SP` from the env file, and a random `SESSION_KEY` (kept if present; `--rotate` replaces it) |

   Add `--refresh-role <role>` for the role the Fabric connection refreshes as: it gets USAGE and
   SELECT on every semantic view database. For a regional Fabric redirect host, add
   `--extra-host wabi-<region>-redirect.analysis.windows.net:443`. Each stage is also its own
   subcommand (`bootstrap`, `grants`, `egress`, `secrets`) with the same flags.
3. Without the env file, provide the tenant and client IDs as `PBIPGEN_TENANT_ID` /
   `PBIPGEN_CLIENT_ID` in `web/app.yml` instead (env wins; the publish wizard disables a mode that
   is not configured and says why). Per-user Microsoft sign-in needs `SESSION_KEY` and "public
   client flows" enabled on the Entra app. Secrets mount only when the service starts, so create
   them before step 4 or redeploy afterwards.
4. Check that `web/app.yml` has the same database, schema and warehouse (`setup.py` warns if not),
   then `uv run apps/snowsight-pbip/scripts/deploy.py deploy --connection <connection> --role PBIPGEN_OWNER`.
   It runs `skills/pbipgen/scripts/diagnose.py --path app` afterwards as the same role (change it
   with `--diagnose-role`, skip it with `--no-diagnose`) and exits 1 if a check fails. Open the
   app with `snow app open -c <connection>`. Runtime logs:
   `uv run apps/snowsight-pbip/scripts/deploy.py logs --connection <connection> --role PBIPGEN_OWNER --since 30m`.
5. Open `/diagnostics`. Every row should be green; each failure names its fix in
   [docs/troubleshooting.md](../../docs/troubleshooting.md).

The service is an *application service*: inspect it with `SHOW APPLICATION SERVICES`, not
`SYSTEM$GET_SERVICE_STATUS`.

## Develop

`cd web && npm ci`, then `npm run lint`, `npm run typecheck` and `npx next build`. The unit and
browser test suites fake the Snowflake layer and the Fabric transport (browser fakes are enabled
only by `PBIPGEN_E2E=1`); none needs a network or a credential.

### Performance

- Every API response carries a `Server-Timing` header (connect, SQL and total time), shown in the browser's Network tab. Set `PBIPGEN_DEBUG_TIMING=1` to also log one line per request.
- Snowflake connections are reused per caller: one per dev profile locally, and per caller token in the service for `PBIPGEN_CALLER_CONN_TTL_MS` (default 90000). The first request after a restart still pays for the login.
- `next dev` compiles each route on its first hit; time pages with `npx next build && npx next start` before blaming the data.
- Set the app warehouse's `AUTO_SUSPEND` to 300 seconds or more during working hours, so it is not resumed between page loads.
- The preview procedure starts faster when `pbipgen` comes from the Anaconda channel or a stage zip than from `source => 'pypi'`, which resolves packages on each cold start.
- `PBIPGEN_PUBLISH_RECORDS` is read newest first with a `LIMIT`; if it grows to millions of rows, cluster it on `PUBLISHED_AT`.

## Sync

The **Sync** page lists sync jobs (`sql/sync.sql` must be installed; `scripts/setup.py sync` does it),
creates and pauses them, and has a kill switch. A job page previews the plan, runs it or adopts the
baseline, shows the review queue (approve or reject), runs, audit, and rolls back to an earlier
baseline. Scheduled runs act as `PBIPGEN_SYNC_OWNER`; see [docs/sync.md](../../docs/sync.md).

## Security model

- Every Snowflake query runs as the caller, with bound parameters. No shared Snowflake credential exists.
- Fabric tokens stay server-side; the browser holds only an encrypted, `httpOnly` session cookie.
- State-changing routes require a CSRF header. `PUBLISHED_BY` comes from the caller, never the request.
- Logs and errors are redacted; the Fabric client refuses long-running-operation URLs off the service hosts.

## Using the UI

The left pane is a searchable Database > Schema > Semantic view tree. Selecting a view runs a preview and opens the **Model** tab: a diagram of its tables and relationships
(crow's-foot ends, arrows for filter direction, dashed when inactive or limited). Drag tables, scroll to zoom, and click a
table to set its storage mode. The **Storage** tab lists the same tables; change a table to Import, DirectQuery or Dual to override the preset. Mixing Import and DirectQuery across a
relationship raises PBIGEN085 unless you allow limited relationships. The choice carries into the Publish wizard.
After changing `pbipgen/sproc/handler.py`, reinstall the procedures so the preview returns `tables` and `relationships`.
