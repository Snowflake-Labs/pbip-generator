# Bidirectional sync

Reference: [docs/sync.md](../../../docs/sync.md) (who runs what, policy, kill switch). Install and
naming: [Sync is not installed](../../../docs/troubleshooting.md#sync-is-not-installed). Codes
`PBIGEN139`-`PBIGEN154`: [diagnostics](../../../docs/diagnostics.md).

## Install (gated)

1. The stored procedures must be installed first ([stored-procedures.md](stored-procedures.md)):
   `sync.sql` extends `PBIPGEN_PUBLISH_RECORDS`.
2. With PBIP Studio, sync is installed by default as step `65-sync.sh`, after `60-secrets.sh`
   (which creates the secret `PBIPGEN_FABRIC_SP`, JSON with tenant, client ID and secret, from the
   env file). Run it without `--apply`, show the SQL, and say what it does: as admin, the roles
   `PBIPGEN_SYNC_VIEWER`, `PBIPGEN_SYNC_ADMIN`, `PBIPGEN_SYNC_OWNER`, an `ALTER` of the shared
   `PBIPGEN_FABRIC` integration to allow the secret, and the grants (`PBIPGEN_SYNC_ADMIN` to the
   owner and user roles); then, as owner, the sync schema, tables and procedures from the stage
   (`--source stage`). There is no separate sync network rule: it reuses `PBIPGEN_FABRIC_EGRESS`.
   Apply only after a yes. `install.sh --no-sync` leaves it out.
3. Without PBIP Studio, an administrator creates the secret, rule and integration listed in the
   header of `sql/sync.sql`, then `uv run apps/snowsight-pbip/scripts/setup.py sync` renders it
   (show the SQL; apply only after a yes).
4. Verify: `diagnose.py --path sync --connection <name>` (`80-verify.sh` runs it).

## Roles

| Role | Can |
| --- | --- |
| `PBIPGEN_SYNC_VIEWER` | preview and read jobs, runs, review items and audit |
| `PBIPGEN_SYNC_ADMIN` | save, pause, resume, unlock, roll back, approve or reject review items |
| `PBIPGEN_SYNC_OWNER` | the privileges a scheduled run needs, for a task handed over to it |

A scheduled run acts as the role that owns the job's task, which is the role that deployed
`sync.sql` unless ownership is transferred to `PBIPGEN_SYNC_OWNER`. Anyone who can save a job can
make that role write to the view the job names. Explain this before the first `SAVE_SYNC_JOB`:
[Who runs what](../../../docs/sync.md#who-runs-what).

## Use

- Read-only, run freely: `PLAN_SYNC_JOB` (a preview of the next run) and `SELECT` from the sync
  tables.
- Gated: `SAVE_SYNC_JOB` (creates or replaces the job's task), `RUN_SYNC_JOB`, `APPLY_SV_REVIEW`,
  `ROLLBACK_SYNC_JOB`, `SET_SYNC_STATE`. Show the call and its arguments first. A writer job can
  change the semantic view; say so.
- The kill switch is `SET_SYNC_STATE('PAUSE_ALL')`. In an incident, propose it, but still ask.

In PBIP Studio the Sync page does the same through the UI.

## Failures

- A job is failing or paused itself:
  [A sync job is failing](../../../docs/troubleshooting.md#a-sync-job-is-failing).
- Runs say `SKIPPED`:
  [after a killed run](../../../docs/troubleshooting.md#runs-say-skipped-after-a-killed-run).
  Before proposing `UNLOCK`, check that no run is in progress (the latest row in
  `PBIPGEN_SYNC_RUNS` for the job and `SHOW TASKS`).
- `PBIGEN151` on a writer run, `PBIGEN152` for a second writer: [docs/sync.md](../../../docs/sync.md).
