# CLI

Every flag is in [As a CLI](../../../docs/usage.md#as-a-cli),
[Regenerating into an existing project](../../../docs/usage.md#regenerating-into-an-existing-project)
and [Steering generation with `pbipgen.yml`](../../../docs/usage.md#steering-generation-with-pbipgenyml).
Every `PBIGEN###` code is in [diagnostics.md](../../../docs/diagnostics.md).

## Inputs to collect

The semantic view as `DB.SCHEMA.VIEW`, the connection name, the warehouse the Power BI model
will query (`--warehouse`), the storage mode (`--mode`: `directQuery` by default, `import`, `dual`
or `composite`), and whether there is an existing project to regenerate into.

## First generation

1. `pbipgen describe <view> --connection <name>`, read-only. Show the diagnostics summary: an
   `ERROR` means that measure will not be emitted, a `WARNING` means it is emitted as a fallback.
2. `pbipgen generate <view> --connection <name> --warehouse <wh> --output-dir <dir>`. Allowed
   without asking only if `<dir>` does not exist or is empty; otherwise ask.
3. Tell the user to open `<dir>/<name>.pbip` in Power BI Desktop
   ([Open the project](../../../docs/quickstart/pbip-from-snowflake-semantic-view.md#open-the-project-in-power-bi-desktop)).
   Commit `.pbipgen/manifest.json` with the project.

## Regenerating an edited project (gated)

1. Copy the project to a scratch directory and run `generate --merge-into <scratch>`.
2. Run `pbipgen diff <project> <scratch>` and show the result, plus any `PBIGEN110`-`PBIGEN115`.
3. Explain `--respect-edits` (keep hand edits to generated objects) and `--keep-orphans` (keep
   objects the view no longer declares) if any of those codes appear.
4. Only after a yes, run `--merge-into <project>` with the same flags.

`PBIGEN112` or `PBIGEN113` means the merge refused and wrote nothing.

## Overlay and CI exit codes

- A `pbipgen.yml` passed with `--config` steers storage, display folders, hierarchies and
  formats. `PBIGEN120` / `PBIGEN121` mean the file is wrong and nothing was written.
- `validate` exits 0 even when metrics are refused. Add `--fail-on error` to make that fail.
- For a GitHub Action or Azure DevOps setup, point to [In CI](../../../docs/usage.md#in-ci).

## Common failures

- `model is not valid for serialization`:
  [troubleshooting](../../../docs/troubleshooting.md#model-is-not-valid-for-serialization).
- A measure is missing:
  [A metric silently got no measure](../../../docs/troubleshooting.md#a-metric-silently-got-no-measure).
- Desktop errors: see [troubleshoot.md](troubleshoot.md).
