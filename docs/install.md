# Install PBIP Studio and the procedures

A manual, step-by-step install of the PBIP Studio app and its stored procedures on a Snowflake
account. Each step is one script in [`skills/pbipgen/scripts/install/`](../skills/pbipgen/scripts/install/).
Every script **prints what it would do** and changes nothing until you add `--apply`, so you can
read the SQL first. The `pbipgen` agent skill drives the same scripts and asks for a yes before
each `--apply`.

The CLI, the Python library and the stored procedures on their own need none of this; see
[Usage → Installation](usage.md#installation). For problems see [troubleshooting](troubleshooting.md).

## Prerequisites

- A clone of this repository.
- [`snow` CLI](https://docs.snowflake.com/en/developer-guide/snowflake-cli/index) 3.34 or later,
  [`uv`](https://docs.astral.sh/uv/), `node`, `python3`.
- An existing `snow` connection (`snow connection add`). The scripts reuse it and switch roles with
  `--role`; they never write `connections.toml`.
- A user who can use an admin role (default `ACCOUNTADMIN`) and the owner role the install creates.
- Optional, for publishing to Fabric: an Entra app (service principal) with a tenant ID, client ID
  and client secret ([setup](usage.md#setting-up-a-service-principal)).

## Steps

Run from the repository root. Replace `default` with your connection.

| Step | Script | Runs as | Creates |
| --- | --- | --- | --- |
| 0 | `00-preflight.sh` | your connection's role | nothing (checks tools, connection, local diagnose) |
| 1 | `10-env.sh` | local only | the env file `.env.deploy` (mode 600, git-ignored) |
| 2 | `20-bootstrap.sh` | admin | owner, user and refresh roles, the database and schema, the warehouse grant |
| 3 | `30-procedures.sh` | owner | the export and publish procedures, stages |
| 4 | `40-egress.sh` | owner, then admin | network rule `PBIPGEN_FABRIC_EGRESS`, integration `PBIPGEN_FABRIC` (Fabric only) |
| 5 | `50-grants.sh` | admin | USAGE and SELECT on every semantic view database for the roles |
| 6 | `60-secrets.sh` | owner | `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, `FABRIC_SP`, `SESSION_KEY` secrets, and `PBIPGEN_FABRIC_SP` (the same three values as JSON, for sync) (Fabric only) |
| 6b | `65-sync.sh` | admin, then owner | sync roles `PBIPGEN_SYNC_*`, `PBIPGEN_FABRIC_SP` added to the `PBIPGEN_FABRIC` integration, the sync grants, then the sync tables and procedures ([sync](sync.md)) |
| 7 | `70-deploy.sh` | owner | the `PBIP_STUDIO` service (`snow app deploy`) |
| 8 | `80-verify.sh` | owner | nothing (diagnose of the app and sync, log scan, redirect host check) |
| 99 | `99-teardown.sh` | admin, owner | nothing: it removes what the install created |

```bash
S=skills/pbipgen/scripts/install

$S/00-preflight.sh --connection default
$S/10-env.sh --connection default --warehouse XSMALL --discover-dbs --grant-to-user MYUSER
$S/20-bootstrap.sh            # prints the SQL
$S/20-bootstrap.sh --apply    # runs it
# ... repeat print, then --apply, for 30, 40, 50, 60, 65, 70
$S/80-verify.sh
```

`install.sh` runs steps 0 and 2 to 8 in order and stops at the first failure
(`install.sh --apply --skip 40 --skip 60 --no-sync` for an install without Fabric). Bidirectional
sync (step 6b) is installed by default; `--no-sync` (the same as `--skip 65`) leaves it out, and
`PBIPGEN_SYNC=0` in the env file stops `80-verify.sh` checking for it. It is print-only unless
you pass `--apply`. All scripts take `--env-file FILE` (default `.env.deploy`) and `--connection NAME`
(default `PBIPGEN_CONNECTION` from the env file). Re-running any step is safe.

## The env file

`10-env.sh` writes it; you can also copy [`.env.example`](../.env.example) and edit it. Keys:

| Key | Meaning |
| --- | --- |
| `FABRIC_TENANT_ID`, `FABRIC_CLIENT_ID`, `FABRIC_SP` | Entra tenant, client ID and client secret. `PBIPGEN_PBI_*` are accepted as fallbacks. Fabric only. |
| `PBIPGEN_CONNECTION` | the `snow` connection to use |
| `PBIPGEN_DATABASE`, `PBIPGEN_SCHEMA`, `PBIPGEN_WAREHOUSE` | where the app lives (defaults `PBIPGEN`, `EXPORTS`); must match `web/app.yml` |
| `PBIPGEN_ADMIN_ROLE`, `PBIPGEN_SERVICE_OWNER_ROLE`, `PBIPGEN_USER_ROLE`, `PBIPGEN_REFRESH_ROLE` | role names |
| `PBIPGEN_SEMANTIC_VIEW_DBS` | databases whose semantic views the roles may read |
| `PBIPGEN_GRANT_TO_USERS` | users who receive the roles |
| `PBIPGEN_EXTRA_HOSTS` | extra egress hosts; normally empty ([Egress hosts](#egress-hosts)) |
| `PBIPGEN_SYNC` | `0` if you installed with `--no-sync`, so `80-verify.sh` skips the sync checks |

If your credentials live in another env file under different names, copy them across without
printing them:

```bash
$S/10-env.sh --connection default --warehouse XSMALL --discover-dbs \
  --from-env ../other/.env \
  --map PBISV_PBI_TENANT_ID=FABRIC_TENANT_ID \
  --map PBISV_PBI_CLIENT_ID=FABRIC_CLIENT_ID \
  --map PBISV_PBI_CLIENT_SECRET=FABRIC_SP
```

The scripts never print or read secret values; `setup.py` reads them itself and sends them to
Snowflake on stdin. `10-env.sh` refuses to overwrite an existing file without `--force`.

## Egress hosts

Check this before step 4 so publishing works the first time.

1. The rule `PBIPGEN_FABRIC_EGRESS` always holds three hosts: `login.microsoftonline.com`,
   `api.fabric.microsoft.com` and `api.powerbi.com`, all on port 443. `40-egress.sh` prints the
   final list (`-- egress hosts (N): ...`) at the top of its SQL; read it before `--apply`.
2. A regional redirect host such as `wabi-<region>-redirect.analysis.windows.net` is **normally not
   needed**: the app polls Fabric's long-running operations by their operation id on
   `api.fabric.microsoft.com`. It only follows a regional `Location` when Fabric answers without an
   operation id.
3. Add a host to `PBIPGEN_EXTRA_HOSTS` (comma-separated, `host:443`) only when a publish fails with
   `PBIGEN132` and the log names it, or your network team requires it up front. Your tenant's host
   is the **Cluster URI** in Power BI > Help (?) > About Power BI; use its host name, for example
   `wabi-uk-south-b-primary-redirect.analysis.windows.net:443`.
4. The sync procedures share the same rule and the `PBIPGEN_FABRIC` integration; step 6b only adds
   their `PBIPGEN_FABRIC_SP` secret to it. There is no separate sync rule.

`40-egress.sh` creates the rule and then `ALTER`s it, so an existing rule gets the current host
list. `80-verify.sh` scans the service logs for a blocked host (`PBIGEN132`); with `--apply` it adds
the host to `PBIPGEN_EXTRA_HOSTS`, re-runs step 4 and redeploys. Secrets and egress changes only
take effect when the service starts, so redeploy after changing either.

## Tear down

```bash
$S/99-teardown.sh --env-file .env.deploy --connection default --confirm PBIPGEN   # prints the DROPs
```

Add `--apply` to run them. `--confirm` must name the database, typed by hand. The live `PBIPGEN`
database also needs `--allow-live`, and the shared `PBIPGEN_FABRIC` integration is only dropped with
`--drop-integration`.
