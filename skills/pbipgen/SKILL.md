---
name: pbipgen
description: >-
  Install, use and troubleshoot pbipgen, which turns a Snowflake semantic view into a Power BI
  project (PBIP / TMDL): the `pbipgen` CLI, the Snowflake stored procedures, PBIP Studio on
  Snowflake App Runtime, the Python library, publishing to Fabric, and bidirectional sync.
  Triggers: "deploy PBIP Studio", "snow app deploy", "generate a PBIP from a semantic view",
  "pbipgen generate", "pbipgen describe", "pbipgen validate", "pbipgen publish", "--merge-into",
  "EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW", "EXPORT_TMDL_FROM_SEMANTIC_VIEW", "install the
  stored procedures", "publish to Fabric", "sync job", "SKIPPED", "No semantic views found",
  "Publish history is unavailable", "PBIGEN###", "PBIGEN132", "PBIGEN136", "invalid_client".
  Do NOT use for authoring or editing the semantic views themselves.
---

# pbipgen

A router. Pick the path and the intent, then read exactly one reference file (plus
`references/troubleshoot.md` when something is failing). The docs hold every command and flag;
this skill adds the order, the checks and the confirmation gates. It assumes a clone of the
repository: pbipgen is not on PyPI yet ([Installation](../../docs/usage.md#installation)).

## 1. Classify

**Path.** If the user has not said, ask: "Do you want a UI in Snowsight, a command on your
machine, or SQL you can call from Snowflake?"

| Path | Signals | Reference |
| --- | --- | --- |
| PBIP Studio (App Runtime) | Snowsight app, `snow app`, `/diagnostics`, Publish wizard, History page | [app-runtime.md](references/app-runtime.md) |
| CLI | `pbipgen describe/generate/validate/diff`, `--output-dir`, `--merge-into`, `pbipgen.yml` | [cli.md](references/cli.md) |
| Stored procedures | `CALL EXPORT_...`, `install.sql`, `deploy_sproc.py`, Git repository object | [stored-procedures.md](references/stored-procedures.md) |
| Python library | `import pbipgen`, `extract`, `build`, `create_pbip` | [python.md](references/python.md) |
| Publish to Fabric | `pbipgen publish`, workspace, service principal, `PBIGEN130`-`PBIGEN138` | [publish.md](references/publish.md) |
| Sync | sync job, `SAVE_SYNC_JOB`, `SET_SYNC_STATE`, review queue, `PBIGEN139`-`PBIGEN154` | [sync.md](references/sync.md) |

**Intent.** Install or deploy, use, or troubleshoot. Nothing installed yet: start with
[install.md](references/install.md). Troubleshoot: run the diagnose script first, then read
[troubleshoot.md](references/troubleshoot.md).

Out of scope here, pointer only: CI and the GitHub Action ([In CI](../../docs/usage.md#in-ci)),
and Apache OSSIE input ([From an Apache OSSIE model](../../docs/usage.md#from-an-apache-ossie-model)).

## 2. Gates (every path)

- Never print a secret value, never read `.env`, and never ask the user to paste a secret into
  the chat. Secrets are created from a local env file the user fills in; you may read the key
  *names* of a file the user names (never its values), and `setup.py secrets` reads the values
  itself. Mask anything secret-like you do see to its first and last 3 characters.
- Never write `connections.toml` or any connection file. Use the user's existing connection and
  `--role` to switch roles.
- **Run freely** (read-only): `pbipgen validate`, `pbipgen describe`, `pbipgen diff`,
  `publish --dry-run`, `SHOW` / `DESCRIBE`, `scripts/diagnose.py`, `/diagnostics`,
  `snow app events` and `deploy.py logs`, and any `setup.py` command or `skills/pbipgen/scripts/install/*.sh`
  script *without* `--apply` (it only prints SQL).
- **Run without asking:** `pbipgen generate --output-dir` into a directory that does not exist or
  is empty.
- **Show, then wait for an explicit yes:**
  - `generate --merge-into DIR`: run `pbipgen diff` against a copy first and show it.
  - `pbipgen publish`: always run the same command with `--dry-run` first and show the plan.
  - `setup.py ... --apply`, `install/*.sh --apply` (except 00 and 10), `install/99-teardown.sh`,
    `tools/deploy_sproc.py`, `sql/install.sql` or `sql/sync.sql`,
    `deploy.py deploy`: show the SQL or say what will be created and where.
  - `SAVE_SYNC_JOB`, `SET_SYNC_STATE`, `APPLY_SV_REVIEW`, `ROLLBACK_SYNC_JOB`, and any `GRANT`,
    `CREATE`, `ALTER` or `DROP`.
  - A yes covers the command that was shown, not the next one.
- Stage, commit or push nothing in git unless the user asks.

## 3. Running SQL

If the agent has a Snowflake SQL tool (Cortex Code does), run read-only SQL through it with the
user's connection. Otherwise use `snow sql -c <connection> -q "..."`. Shell steps (`uv run ...`,
`snow app deploy`) are the same in both agents. Ask for the connection name once and reuse it.

## 4. Diagnose

```bash
python skills/pbipgen/scripts/diagnose.py --path {cli,sproc,app,sync,all} \
    [--connection <name>] [--role <role>] [--database PBIPGEN] [--schema EXPORTS]
```

Standard library only and read-only: local tool checks, then `SHOW` queries when `--connection`
is given. Use the role that owns the service (`--role PBIPGEN_OWNER`): other roles may not see
the secrets. Each `FAIL` names the section of [docs/troubleshooting.md](../../docs/troubleshooting.md)
that fixes it. It exits 1 if anything fails.

## 5. Finish

Say what changed in the account (objects created, grants applied) and what is left for the user.
After any Fabric work, remind them to pause the Fabric capacity if it is pay-as-you-go (someone
with Azure access does this).
