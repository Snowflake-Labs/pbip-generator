<!--
Copyright 2026 Snowflake Inc.
SPDX-License-Identifier: Apache-2.0
-->

# Troubleshooting

Symptom first, in two parts: [the generator, Power BI Desktop and Fabric](#generator-desktop-and-fabric),
then [PBIP Studio and sync](#pbip-studio-and-sync). For the `PBIGEN###` codes in general see
[diagnostics.md](diagnostics.md); for what the generator deliberately cannot do, see
[known limitations](known-limitations.md).

# Generator, Desktop and Fabric

## ModuleNotFoundError: No module named sqlglot

`ModuleNotFoundError: No module named 'sqlglot'` means the Python interpreter running the command
does not have this repository's dependencies installed. With the intended virtual environment
active, run `python -m pip install -e ".[dev]"`, check it with
`python -c "import sqlglot, snowflake.snowpark"`, and retry.

## model is not valid for serialization

`pbipgen generate` or `validate` printed this with a list of problems and exited non-zero. This is
`Model.validate()` catching a structural problem, and nothing was written. Iterate offline against
a captured fixture, which is faster than a live `generate`:

```bash
pbipgen validate examples/corpus/full_order_chain.json
```

## A metric silently got no measure

Read the diagnostics that `describe` and `generate` print after the output. A refused expression
(`ROW_NUMBER` or `RANK`, a window frame outside the supported set, a subquery, `COUNT` over an
expression, and a few others) drops that one measure and reports why, with a stable `PBIGEN###`
code, instead of emitting a best-effort guess. A measure that loads and refreshes but reports a
subtly wrong number is worse than one that is missing. Add `--fail-on error` to make CI fail on it.

## We cannot convert the value null to type Text

Power BI Desktop fails to load the model with:

```
OLE DB or ODBC error: [Expression.Error] We cannot convert the value null to type Text..
ProviderCode: 0xc1060000
```

**Cause.** A defect in Power BI Desktop's Snowflake connector on its key-pair authentication path,
not in pbipgen's output: it reproduces with Desktop's own **Get Data → Snowflake** on a blank
report. The `[Implementation="2.0"]` option in the generated M was ruled out. Fixed in Power BI
Desktop releases from August 2026.

**Fix.** Update Power BI Desktop. On an older Desktop, edit the Snowflake data source credentials
and authenticate with a programmatic access token (PAT) or username and password instead of a
private key.

## Couldn't fold this operation into the data source (10704)

`Couldn't fold this operation into the data source ... ErrorCode = 10704` on a visual that breaks a
measure down by a column of another table, in DirectQuery. Keep the breakdown dimension on the
measure's table, or regenerate with `--mode import`. See
[Cross-table fold (10704)](known-limitations.md#cross-table-fold-10704) for the shapes that
trigger it.

## DMTS_DatasourceHasNoCredentialError

A refresh or query of a published model fails because its Snowflake data source has no bound
credential. A freshly published model starts this way when it was published with `--no-bind`, or
when the workspace has no Fabric Snowflake connection for its server and warehouse. Create the
connection ([step 5 of the service-principal setup](usage.md#setting-up-a-service-principal)) and
publish again.

# PBIP Studio and sync

For a deployed PBIP Studio, open `/diagnostics` before anything else: it runs the
checks below as the signed-in user and prints the fix for each failure.

Most deployment failures are silent. Under restricted caller's rights a missing grant gives zero
rows, not an error, and a secret changed after the service started is simply not seen.

## Unstyled page or missing images

**Cause.** The standalone Next.js build did not copy `.next/static` and `public` next to
`server.js`, so every asset returns 404.

**Check.** Open the browser's network tab; `/_next/static/...` requests fail.

**Fix.** Rebuild and redeploy from `apps/snowsight-pbip/web` with `uv run apps/snowsight-pbip/scripts/deploy.py deploy --connection <name>`.
Do not copy a partial build output by hand.

## No semantic views found

**Cause.** Almost always a missing caller grant. The app acts as the signed-in user, but only with
privileges the service owner role holds as `CALLER` grants. Without them `SHOW SEMANTIC VIEWS`
returns no rows and no error.

**Check.** `/diagnostics`, the "Semantic views visible" row. Then confirm the user can see the view
in Snowsight.

**Fix.** Render and review the grants, then apply them:

```bash
uv run apps/snowsight-pbip/scripts/setup.py grants --database PBIPGEN --schema EXPORTS \
  --service-owner <owner role> --model-role <role> --semantic-view-db <database>
```

Add `--apply --connection <name>` once the printed SQL looks right. Repeat `--semantic-view-db`
for every database that holds a semantic view. With an env file from a full deploy,
`setup.py all --env-file <file> --stage grants` renders the same SQL.

## Procedures missing

**Cause.** The four procedures the app calls (`EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW`,
`PREVIEW_PBIP_FROM_SEMANTIC_VIEW`, `PLAN_FABRIC_PUBLISH` and `REHASH_FABRIC_RECORD`) are not
installed in the app schema, or the caller cannot see them.

**Fix.** Install them with `uv run tools/deploy_sproc.py --kind all --role <service owner>` (the
default `--kind tmdl` installs only one), or `setup.py all --env-file <file> --stage procedures`,
then run the grants above. They need `USAGE` for the model role and
`INHERITED CALLER USAGE ON ALL PROCEDURES` for the service owner role.

## Publish history is unavailable

**Message.** `The owner role ... must have at least one CALLER privilege granted on TABLE
...PBIPGEN_PUBLISH_RECORDS`.

**Cause.** The service owner role has no caller grant on the publish records table.

**Fix.** `GRANT INHERITED CALLER SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA <db>.<schema> TO
ROLE <service owner>`. `apps/snowsight-pbip/scripts/setup.py grants` includes it.

## Secret changed but nothing happened

**Cause.** Secrets are mounted when the service starts. Editing or recreating one has no effect on
a running service. The secret `name` in `app.yml` must also equal its mount directory
(`/secrets/<name>`).

**Check.** `python skills/pbipgen/scripts/diagnose.py --path app --connection <name> --role
<service owner>`: the "secret mounting" check fails and names every secret created after the
service last started (its creation, resume or newest deployed version).

**Fix.** Redeploy: `uv run apps/snowsight-pbip/scripts/deploy.py deploy --connection <name> --role <service owner>`. Then check `/diagnostics`.

## PBIGEN130 to PBIGEN137

| code | usual cause in PBIP Studio | fix |
| --- | --- | --- |
| `PBIGEN130` | The identity cannot see the workspace. | Add the service principal (or the user) to the workspace with at least Contributor. |
| `PBIGEN131` | Workspace is not on a Fabric or Premium capacity. | Assign a capacity, and check it is running. |
| `PBIGEN132` | See [below](#pbigen132-could-not-reach-the-service). | Egress. |
| `PBIGEN133` | Fabric refused the definition. | Read the detail; it carries the service message. |
| `PBIGEN134` | No matching Fabric Snowflake connection, or more than one. | Create or share exactly one for the server and warehouse ([setup](usage.md#setting-up-a-service-principal)). |
| `PBIGEN135` | Take-over or connection binding failed. | The identity must own the dataset and may use the connection. |
| `PBIGEN136` | See [below](#pbigen136-invalid_client). | Secret or API permission. |
| `PBIGEN137` | Refresh failed, usually Snowflake access. | See [refresh role](#refresh-failed-pbigen137). |

## PBIGEN132: could not reach the service

**Cause.** The container cannot open a connection to a Microsoft host. The egress rule
`PBIPGEN_FABRIC_EGRESS` must list every host, and the external access integration must include
the rule.

**Check.** `/diagnostics` shows one "Egress to <host>" row each, with the network error code
(`ENOTFOUND`, `ETIMEDOUT`). Runtime logs: from `web/`, `uv run apps/snowsight-pbip/scripts/deploy.py logs --connection <name> --since 30m`.

Every PBIGEN132 log line names the host it tried, with any token redacted.

**Fix.** Add the missing host to the rule with `uv run apps/snowsight-pbip/scripts/setup.py egress --extra-host
<host>` (or `PBIPGEN_EXTRA_HOSTS` in the env file), review, apply, then redeploy.

`setup.py egress` (and `40-egress.sh`) creates the rule if it is missing and then runs
`ALTER NETWORK RULE ... SET VALUE_LIST`, so a rule that already exists picks up new hosts; the
printed SQL starts with the final host list. The app polls Fabric long-running operations by
operation id on `api.fabric.microsoft.com`, so a regional
`wabi-<region>-redirect.analysis.windows.net:443` host is normally not needed. It is only followed
when Fabric answers without an operation id; then the log names it. Your tenant's host is the
Cluster URI in Power BI > Help > About. `80-verify.sh` finds such a host in the logs and, with
`--apply`, adds it to `PBIPGEN_EXTRA_HOSTS`, re-runs the egress step and redeploys
([egress hosts](install.md#egress-hosts)).

## Env file keys do not match

**Cause.** `setup.py` reads `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID` and `FABRIC_SP` (or the
`PBIPGEN_PBI_*` equivalents). An env file from another tool may use other names.

**Fix.** Copy the values across without printing them: `10-env.sh --from-env FILE --map SRC=DST ...`
([install guide](install.md#the-env-file)).

## PBIGEN136: invalid_client

**Cause.** The service principal secret is stale, wrong, or the Entra app lacks the API
permission. `AADSTS650057` ("invalid resource") means the app has no Power BI API permission.

**Fix.** Create a new client secret in Entra, replace the `FABRIC_SP` Snowflake secret from a local
file (never paste the value into a command that is logged), and redeploy. For `AADSTS650057`, add
the Power BI Service API permission to the Entra app and grant admin consent.

## Device sign-in is not configured

**Cause.** `SESSION_KEY` is missing or shorter than 16 characters, or the tenant or client ID is
missing, or "public client flows" is off on the Entra app.

**Fix.** Create the secrets, enable public client flows, redeploy.

## Refresh failed (PBIGEN137)

The dataset refreshes as the role of the Fabric Snowflake connection (for example `PBI_SVC_ROLE`),
not as the person publishing. That role needs `USAGE` on the database and every schema, and
`SELECT` on every table and view the model reads, in every database. Pass `--refresh-role` to
`apps/snowsight-pbip/scripts/setup.py grants` to render these.

## Errors that say INTERNAL, or HTTP 401

`INTERNAL` hides the cause from the browser by design; the redacted cause is in the service log
(`uv run apps/snowsight-pbip/scripts/deploy.py logs --connection <name> --since 30m`). A 401 means the caller token header is missing:
open the app through its Snowflake URL, not a direct address.

## snow command problems

- `snow app deploy` is unknown, or deploy fails oddly: you need snowflake-cli 3.34 or later. Check
  `snow --version`.
- `--last` is not an option; use `snow app events --since 30m`.
- Run `snow app deploy` and `snow app events` from `apps/snowsight-pbip/web`, where `app.yml` lives.

## Sync is not installed

The Sync page and the health check read the objects that `sql/sync.sql` creates. Without it
the health check shows "skipped" and the Sync page says sync is not installed. The install
includes it by default (step `65-sync.sh`), unless it ran with `--no-sync`. Run
`skills/pbipgen/scripts/install/60-secrets.sh` and then `65-sync.sh`, each printed first and then
with `--apply`. Outside the install scripts, create the secret and the external access integration
first (the header of `sql/sync.sql` lists the statements), then run
`uv run apps/snowsight-pbip/scripts/setup.py sync`, adding `--apply --connection <name>` once the
printed SQL looks right. If the objects exist but cannot be read, grant `PBIPGEN_SYNC_VIEWER` to the
role.

**Shared objects.** The app and sync use the same network rule and integration for the same Entra
app; only the secret differs in shape:

| | PBIP Studio | sync procedures |
| --- | --- | --- |
| client secret | `FABRIC_SP` (with `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`) | `PBIPGEN_FABRIC_SP` (a JSON of all three, made by step 6 from the same values) |
| network rule | `PBIPGEN_FABRIC_EGRESS` | `PBIPGEN_FABRIC_EGRESS` |
| external access integration | `PBIPGEN_FABRIC` | `PBIPGEN_FABRIC` |

Step `65-sync.sh` `ALTER`s the integration to allow `PBIPGEN_FABRIC_SP` as an authentication
secret. An older sync install may have its own rule `PBIPGEN_FABRIC_RULE`; `diagnose.py --path
sync` accepts either.

## A sync job is failing

Open the job on the Sync page and read the latest run and the audit trail. A job pauses itself
after repeated failures; fix the cause (a missing grant on the view, an expired Fabric secret,
a deleted model) and resume it. `PBIGEN136` means the secret is stale, as above.

## Runs say SKIPPED after a killed run

A run that is killed mid-way keeps its lock for up to 30 minutes, and runs in that window report
`SKIPPED`. To clear it sooner, call `CALL SET_SYNC_STATE('UNLOCK', '<job id>')` (needs
`PBIPGEN_SYNC_ADMIN`; recorded as an `UNLOCK` audit row). Only do this when no run is actually in progress.

## "upstream request timeout" or "not valid JSON" while publishing

**Cause.** The Snowflake ingress gateway cuts any single request at about 60 to 90 seconds and answers
with plain text (`upstream request timeout`, HTTP 504). Planning and publishing can take minutes, so
both run as background jobs: `POST /api/publish/plan` and `POST /api/publish/apply` return a job id at
once, and the page polls `GET /api/jobs/status?id=...`, showing each stage and how long it took. Jobs are
held in memory, so a service restart loses them; the page then says the job is no longer tracked.

**Check.** If the page reports that the publish is not tracked, open the Fabric workspace: the publish
usually finished. The History page lists completed publishes.
