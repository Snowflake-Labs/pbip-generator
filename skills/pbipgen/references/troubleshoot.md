# Troubleshoot

Every fix lives in [docs/troubleshooting.md](../../../docs/troubleshooting.md); every `PBIGEN###`
code in [diagnostics.md](../../../docs/diagnostics.md). Diagnose read-only first, then propose the
fix, then gate it like any other change.

## Check sequence

1. Ask which path, and for the exact message or code. Do not guess from a paraphrase.
2. Run `python skills/pbipgen/scripts/diagnose.py --path <path> [--connection <name>]
   [--database <db> --schema <schema>]`. Every `FAIL` names a section below.
3. Per path, look further:
   - **CLI / Python:** re-run with `--diagnostics-format json` and read the codes.
   - **Stored procedures:** `SHOW PROCEDURES IN SCHEMA <db>.<schema>` as the failing role, not an
     admin role; `EXECUTE AS CALLER` means grants on the caller's role decide.
   - **PBIP Studio:** open `/diagnostics` as the affected user, then the service log
     (`uv run apps/snowsight-pbip/scripts/deploy.py logs --connection <name> --since 30m`).
     Missing grants give zero rows, not errors.
   - **Sync:** the latest rows in `PBIPGEN_SYNC_RUNS` and `PBIPGEN_SYNC_AUDIT` for the job.
4. Match the symptom below and follow the link.
5. After the fix, run the same check again and show that it passes.

## Symptom index

| Symptom | Path | Section |
| --- | --- | --- |
| `No module named 'sqlglot'` | CLI | [ModuleNotFoundError](../../../docs/troubleshooting.md#modulenotfounderror-no-module-named-sqlglot) |
| `model is not valid for serialization` | CLI | [not valid for serialization](../../../docs/troubleshooting.md#model-is-not-valid-for-serialization) |
| A metric has no measure | CLI, procedures, app | [no measure](../../../docs/troubleshooting.md#a-metric-silently-got-no-measure) |
| `We cannot convert the value null to type Text` | Desktop | [null to Text](../../../docs/troubleshooting.md#we-cannot-convert-the-value-null-to-type-text) |
| `Couldn't fold this operation` (10704) | Desktop | [folding](../../../docs/troubleshooting.md#couldnt-fold-this-operation-into-the-data-source-10704) |
| `DMTS_DatasourceHasNoCredentialError` | Fabric | [no credential](../../../docs/troubleshooting.md#dmts_datasourcehasnocredentialerror) |
| `PBIGEN110`-`PBIGEN116`, merge aborted | CLI | [cli.md](cli.md), [diagnostics](../../../docs/diagnostics.md) |
| `PBIGEN120` / `PBIGEN121`, nothing generated | CLI | fix `pbipgen.yml`; [overlay](../../../docs/usage.md#steering-generation-with-pbipgenyml) |
| Procedure does not exist or not authorized | procedures, app | [Procedures missing](../../../docs/troubleshooting.md#procedures-missing) |
| Unstyled page, missing images | app | [unstyled page](../../../docs/troubleshooting.md#unstyled-page-or-missing-images) |
| No semantic views found | app | [no semantic views](../../../docs/troubleshooting.md#no-semantic-views-found) |
| Publish history is unavailable | app | [publish history](../../../docs/troubleshooting.md#publish-history-is-unavailable) |
| Secret changed, no effect | app | [secret changed](../../../docs/troubleshooting.md#secret-changed-but-nothing-happened) |
| `PBIGEN130`-`PBIGEN137` | publish, app | [fix table](../../../docs/troubleshooting.md#pbigen130-to-pbigen137) |
| `PBIGEN132`, `ENOTFOUND`, `ETIMEDOUT` | publish, app | [could not reach](../../../docs/troubleshooting.md#pbigen132-could-not-reach-the-service) |
| `PBIGEN136`, `invalid_client`, `AADSTS650057` | publish, app, sync | [invalid_client](../../../docs/troubleshooting.md#pbigen136-invalid_client) |
| Device sign-in is not configured | app | [device sign-in](../../../docs/troubleshooting.md#device-sign-in-is-not-configured) |
| `PBIGEN137`, refresh failed | publish, app | [refresh role](../../../docs/troubleshooting.md#refresh-failed-pbigen137) |
| `INTERNAL`, HTTP 401 | app | [INTERNAL or 401](../../../docs/troubleshooting.md#errors-that-say-internal-or-http-401) |
| `snow app deploy` unknown, `--last` rejected | app | [snow problems](../../../docs/troubleshooting.md#snow-command-problems) |
| Sync page says not installed | sync | [not installed](../../../docs/troubleshooting.md#sync-is-not-installed) |
| Job failing or paused itself | sync | [job failing](../../../docs/troubleshooting.md#a-sync-job-is-failing) |
| Runs say `SKIPPED` | sync | [after a killed run](../../../docs/troubleshooting.md#runs-say-skipped-after-a-killed-run) |
| `PBIGEN151` on a writer run | sync | [Who runs what](../../../docs/sync.md#who-runs-what) |

If nothing matches, collect the code, the command, the version (`python -c "import pbipgen; print(pbipgen.__version__)"`) and the diagnose output
(with secrets masked) and suggest opening an issue.
