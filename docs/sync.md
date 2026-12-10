# Bidirectional sync

`sql/sync.sql` installs a scheduled, two-way sync between a Snowflake semantic view and a Power BI
semantic model. Each job compares three states (the stored BASE snapshot, the view, and the model)
and applies only what the policy lets it apply. Everything else goes to a review queue.

The PBIP Studio install includes it by default: step `65-sync.sh` ([install guide](install.md#steps))
renders `sync.sql` from the stage step 3 uploads to, creates the sync roles, adds the
`PBIPGEN_FABRIC_SP` secret (made by step 6 from the same env file) to the shared `PBIPGEN_FABRIC`
integration, grants `PBIPGEN_SYNC_ADMIN` to the owner and user roles, and creates the sync tables
and procedures. `install.sh --no-sync` leaves it out.

## Who runs what

| Action | Runs as |
| --- | --- |
| Scheduled run (the job's TASK calls `RUN_SYNC_JOB`) | the role that owns the task (`RUN_SYNC_JOB` runs with caller's rights) |
| Preview, save, pause, rollback, migrate (`PLAN_SYNC_JOB`, `SAVE_SYNC_JOB`, ...) | the signed-in caller, who must hold `PBIPGEN_SYNC_VIEWER` or `PBIPGEN_SYNC_ADMIN` |
| Approve or reject a review item (`APPLY_SV_REVIEW`) | the approver (caller's rights); needs `PBIPGEN_SYNC_ADMIN` and DESCRIBE on the view |

**A scheduled run acts as the owner of the job's TASK.** `SAVE_SYNC_JOB` creates the task inside an
owner's-rights procedure, so the task is owned by the role that deployed `sync.sql`, not by
`PBIPGEN_SYNC_OWNER` (verified live). To run as the owner role, suspend the task and
`GRANT OWNERSHIP ON TASK ... TO ROLE PBIPGEN_SYNC_OWNER COPY CURRENT GRANTS`; the role then needs USAGE on the
database, schema and procedures and `OPERATE` is held through ownership. In either case, treat the
points below as written for the owner role. `RUN_SYNC_JOB` runs with caller's rights because
Snowflake refuses `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` inside an owner's-rights procedure
("a function with side effects"; a writer run otherwise fails with `PBIGEN151`), so the task owner
needs READ on the secret, USAGE on the integration, the privileges `PBIPGEN_SYNC_OWNER` holds on the
sync tables, SELECT on every synced view, and the privileges to alter a view a writer job writes. Anyone who can save
a job can therefore cause the owner role to write to the view it names. Grant `PBIPGEN_SYNC_ADMIN`
accordingly, and give the owner role only the views you intend to sync. The audit table is append
only and records the actor and role for every run, decision, rollback and failed notification.

Fabric credentials live in a Snowflake SECRET (`PBIPGEN_FABRIC_SP`, JSON with `tenant_id`,
`client_id`, `client_secret`) and are never written into SQL. The procedures that call Fabric use
the `PBIPGEN_FABRIC` external access integration.

## Policy

A job's `policy` is JSON merged over the defaults. Unknown keys are rejected on save.

| field | default | meaning |
| --- | --- | --- |
| `owners` | expression=SNOWFLAKE; format_string, display_folder, hidden=POWERBI; description, name, exists=REVIEW | who wins an attribute that changed on one side |
| `is_writer` | per job | only a writer job may change the semantic view; one writer per view |
| `auto_apply_pbi` / `auto_apply_sv` | true / false | apply without review |
| `non_writer_drift` | `revert` | `revert`, `keep` or `hold` a Power BI edit on a read-only job |
| `rel_tol` | 1e-6 | tolerance of the numeric equivalence gate |
| `reverse_translator` | `review_only` | `cortex_complete` is an opt-in preview (below) |
| `reverse_model` | `claude-sonnet-5-5` | model used by `cortex_complete` |
| `max_measures_per_run` | 25 | cap on measures translated per run |
| `refresh_after_write` | false | refresh the model after a write; a failed refresh is audited as `REFRESH_FAILED` and is not fatal |

Approving a conflict needs a direction: `APPLY_SV_REVIEW(item_ids, decision, reason, take)` with `take` of `sv` (keep the
view) or `pbi` (keep the model). One call decides at most 100 items. Once an approved item is written its row becomes
`APPLIED`. A second writer for the same view is refused with `PBIGEN152`.

With `cortex_complete`, each proposal is run against Power BI (`executeQueries`) and a scratch copy of the view in
`PBIPGEN_SYNC_SCRATCH`, and the result is recorded as an `EQUIVALENCE` audit event. A mismatch adds `PBIGEN154` to the
review reason; a check that cannot run is marked "equivalence not checked". A report that cannot be read during the
dependency scan is skipped and noted.

Schedules are `USING CRON ...` only, at most every 15 minutes (default `USING CRON 7 * * * * UTC`).

## Notifications and the kill switch

`SET_SYNC_STATE` takes `PAUSE`, `RESUME` or `UNLOCK` with a job id, or `PAUSE_ALL` / `RESUME_ALL`.
`UNLOCK` clears the run lock a killed RUN leaves behind; it is audited and needs
`PBIPGEN_SYNC_ADMIN` (see [Runs say SKIPPED](troubleshooting.md#runs-say-skipped-after-a-killed-run)).

`PBIPGEN_SYNC_SETTINGS` holds the account-wide switch (`GLOBAL_PAUSED`, set by `PAUSE_ALL`) and the
channels used when a run needs review or fails:

- `NOTIFY_WEBHOOK_INTEGRATION`: name of a notification integration for `SYSTEM$SEND_SNOWFLAKE_NOTIFICATION`.
- `NOTIFY_EMAIL_INTEGRATION` and `NOTIFY_EMAIL_TO`: an email integration and recipients for `SYSTEM$SEND_EMAIL`.

Leave a value empty to turn that channel off. Sending is best effort: a failure is recorded as a
`NOTIFY_FAILED` audit row and never fails the run. Each job's warehouse is stored on the job and
used when its task is (re)created, which happens on save.

## Optional: `cortex_complete`

With `reverse_translator: cortex_complete`, a changed Power BI measure is translated to Snowflake SQL
by `AI_COMPLETE` and still goes through the numeric equivalence gate and review; nothing is applied
on the model's word alone. It is a preview. Enabling it needs a Cortex grant for the owner role:

    GRANT DATABASE ROLE SNOWFLAKE.CORTEX_USER TO ROLE PBIPGEN_SYNC_OWNER;

Do not grant it unless you enable the policy.

## Moving from publish records

`MIGRATE_PUBLISH_RECORDS(views)` keys old publish records by Fabric ids. A record does not store its
source view, so you supply a map of `"<workspace>/<item name>"` to the view's FQN. It links an
existing job for the same workspace and model but never creates one.

## Verified live

Run against a real account and a Fabric workspace with a service principal (a disposable schema and
model, dropped afterwards), most recently in 2026; every sync feature was exercised at least twice
in a run-scoped sandbox. The table records the findings.

| Behaviour | Result |
| --- | --- |
| `IS_ROLE_IN_SESSION` inside an owner's-rights procedure | works; `require_role` sees the caller's roles |
| `SAVE_SYNC_JOB` creates the task | yes, owned by the deploying role (see above) |
| `PLAN_SYNC_JOB` then `RUN_SYNC_JOB(..., 'ADOPT')` | `NEEDS_ADOPTION`, then `OK` (needs `PBIPGEN_SYNC_ADMIN`) |
| `RUN` with no change | `NOOP` |
| Change in Snowflake (column description) | `to_pbi: 1`; the model definition carries it |
| Change in Power BI (column description) on a non-writer job | held for review (`APPROVAL`, "write to Snowflake needs approval"); nothing written |
| `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` on an existing view name | succeeds and replaces the view's definition |
| Scheduled task owned by `PBIPGEN_SYNC_OWNER` (`EXECUTE TASK`) | succeeds |
| Fabric long-running operations | the `Location` header can name a regional `wabi-<region>-redirect.analysis.windows.net` host; the client follows `x-ms-operation-id` through `api.fabric.microsoft.com` instead, so it shares the app's egress rule `PBIPGEN_FABRIC_EGRESS` ([shared objects](troubleshooting.md#sync-is-not-installed)) |
| `RUN` interrupted (killed) | the next `RUN` is `SKIPPED` until the lock is cleared ([fix](troubleshooting.md#runs-say-skipped-after-a-killed-run)) |
| Writer job (`is_writer`, `owners.description: POWERBI`, `auto_apply_sv`), Power BI change | the change is written to the view (`to_sv: 1`, view definition changed) and the next `RUN` is `NOOP`. Needs `RUN_SYNC_JOB` as caller's rights: under owner's rights `SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML` fails with `PBIGEN151` |
| `cortex_complete` translator (`AI_COMPLETE` through the gateway; the run used `claude-sonnet-5-5`) | an edited measure aggregate (`SUM` to `AVERAGE`) is stored as an open `UNTRANSLATABLE` review item with `PROPOSED = AVG(LINEITEM.L_EXTENDEDPRICE)` and the model and prompt hash in `REASON`; nothing is applied until it is approved |
| Cron-fired task (a task with a `CRON` schedule, no `EXECUTE TASK`) | fired by itself at the scheduled minute and succeeded; the audit `RUN` row has `ACTOR = SYSTEM` and `to_sv: 1`. The task owner needs the grants listed in `sql/sync.sql` |
| `ORPHANED` status | sticky: it clears only through `SET_SYNC_STATE('RESUME', job)` once the view exists again, and `STATUS_DETAIL` keeps the old text |
| Length of a `RUN` against Fabric | about 4.5 minutes, dominated by the Fabric calls |
