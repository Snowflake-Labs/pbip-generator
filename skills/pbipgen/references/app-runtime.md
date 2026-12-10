# PBIP Studio on Snowflake App Runtime

Commands and flags for every step: the app's [Deploy section](../../../apps/snowsight-pbip/README.md#deploy).
Fixes: [PBIP Studio and sync](../../../docs/troubleshooting.md#pbip-studio-and-sync). This file
adds only the order and the gates.

## 1. Collect inputs

Ask once, in one message: the `snow` connection name, database and schema for the app (defaults
`PBIPGEN` / `EXPORTS`), the warehouse, whether to discover the databases that hold semantic views
(`--discover-dbs`), the users to grant the roles to, whether to publish to Fabric, and where the
Fabric credentials are. Role names default to `PBIPGEN_OWNER`, `PBIPGEN_USER` and (optional)
`PBIPGEN_REFRESH`; the admin role defaults to `ACCOUNTADMIN`.

The user keeps Fabric credentials in a local env file. If they name one, you may list its **key
names only** (`python3 skills/pbipgen/scripts/install/envtool.py keys FILE`). Never read, print or
quote values, never `cat` a file, and do not ask for the secret in the chat. If the key names differ
from `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, `FABRIC_SP`, map them with `10-env.sh --from-env FILE
--map SRC=DST` (values are copied, never shown).

## 2. Run the numbered scripts

The steps are scripts in `skills/pbipgen/scripts/install/` (full table:
[docs/install.md](../../../docs/install.md)). For each one, in order:

1. Run it **without** `--apply`; it only prints. Show the output and the role it runs as.
2. Wait for an explicit yes. A yes covers that script only.
3. Run it again with `--apply`.

Order: `00-preflight.sh`, `10-env.sh`, `20-bootstrap.sh`, `30-procedures.sh`, `40-egress.sh`,
`50-grants.sh`, `60-secrets.sh`, `65-sync.sh`, `70-deploy.sh`, `80-verify.sh`. Skip 40, 60 and 65 if
the user will not publish to Fabric; skip only 65 (`install.sh --no-sync`, and set `PBIPGEN_SYNC=0`)
if they want publishing without bidirectional sync. Before 40, go through the
[Egress hosts](../../../docs/install.md#egress-hosts) checklist with the user: the three fixed hosts
are enough, so only add `PBIPGEN_EXTRA_HOSTS` for a host a `PBIGEN132` names. `10-env.sh` and `00-preflight.sh` change nothing in Snowflake and may run
`--apply` without asking (`10-env.sh` still refuses to overwrite a file without `--force`). Every
script takes `--env-file` and `--connection`; the connection must already exist, and you never
write `connections.toml` or any connection file. Re-running a step is safe.

| Role | Owns or needs | Used for |
| --- | --- | --- |
| `PBIPGEN_OWNER` | owns the database, schema, procedures, stages, secrets, network rule and the service; USAGE on the integration; CALLER grants | steps 30, 40 (rule), 60, 65 (sync objects), 70, 80 |
| `PBIPGEN_USER` | USAGE on the database, schema, procedures and warehouse; READ, WRITE on the exports stage | using the app and calling the procedures |
| `PBIPGEN_REFRESH` | USAGE and SELECT in every semantic view database | the Fabric connection's dataset refresh (`publish --refresh`) |

## 3. Deploy and verify

`70-deploy.sh` refuses to run if `web/app.yml` names a different database, schema or warehouse than
the env file. `80-verify.sh` runs `diagnose.py --path app` and `--path sync` as the owner and scans the logs for
`PBIGEN132` / `ENOTFOUND`; if it names a Fabric redirect host, `80-verify.sh --apply` adds it to
`PBIPGEN_EXTRA_HOSTS`, re-runs step 40 and redeploys (show the print output and get a yes first).
A "secret mounting" failure means redeploy
([Secret changed but nothing happened](../../../docs/troubleshooting.md#secret-changed-but-nothing-happened)).
Then have the user open `/diagnostics` and fix each non-green row from the troubleshooting page.

## 4. Remove

`99-teardown.sh` prints the DROPs. It needs a yes, `--confirm <DATABASE>`, `--allow-live` for the
real `PBIPGEN` database and `--drop-integration` for the shared integration. Never add those flags
on your own.

## 5. Using the app

Walk the user through the app's [Walkthrough](../../../apps/snowsight-pbip/README.md#walkthrough):
pick a view, inspect the model, set storage modes, review diagnostics, then download or publish.
The Publish wizard's Changes step is the dry run; a publish from the UI is the user's own action.
Publishing is described in [publish.md](publish.md), sync in [sync.md](sync.md).

## 6. Finish

Summarize what was created and granted, per role. Remind the user to pause the Fabric capacity
when done (needs someone with Azure access).
