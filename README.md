# pbipgen

> **Community-supported Snowflake-Labs project.** This is not an official Snowflake product, carries no SLA, and is not covered by Snowflake Support. Issues and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
>
> **Live connection to Power BI.** For a live Power BI connection to a Snowflake Semantic View, the preferred and supported option is the **Snowflake XMLA endpoint for Semantic Views** (powered by AtScale), currently in **preview** for Power BI and Excel; see the [AtScale announcement](https://www.atscale.com/press/atscale-snowflake-semantic-views-power-bi-excel/) and [Summit 26 blog post](https://snowflake.atscale.com/blog/snowflake-summit-semantic-views-atscale/). `pbipgen` complements it by exporting a plain-text PBIP project (DirectQuery or Import) that you can commit to Git and deploy through Fabric.

Export a [Power BI Project](https://learn.microsoft.com/power-bi/developer/projects/projects-overview) (`.pbip` + TMDL) directly from a **Snowflake Semantic View** or an **Apache OSSIE** semantic model; no manual modeling in Power BI Desktop, and no data written back to the account.

The Power BI analogue of [`SYSTEM$EXPORT_TDS_FROM_SEMANTIC_VIEW`](https://docs.snowflake.com/en/sql-reference/functions/system_export_tds_from_semantic_view) (Tableau's built-in semantic-view export), usable as a CLI, a GitHub Action, a Snowflake stored procedure, or a Snowflake app.

Start with the [end-to-end quickstart](docs/quickstart/pbip-from-snowflake-semantic-view.md) to create a semantic view, generate and inspect DirectQuery and Import projects, open one in Power BI Desktop, and export a downloadable PBIP or TMDL zip from a Snowflake stored procedure.

## Quick start

`pbipgen` is not yet on PyPI; install it from a clone (Python ≥3.11):

```bash
git clone https://github.com/Snowflake-Labs/pbip-generator.git
cd pbip-generator
python -m venv .venv && source .venv/bin/activate
pip install -e ".[snowflake]"

pbipgen validate examples/corpus/full_order_chain.json   # offline, no connection needed
pbipgen describe MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW --connection default
pbipgen generate MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW --connection default \
    --output-dir out --warehouse XSMALL
```

A plain `pip install -e .` is enough for the library and the offline `pbipgen validate` command; the live `pbipgen describe` and `pbipgen generate` commands open a Snowpark session and need the `snowflake` extra. `--connection` names a `snow` CLI connection. To deploy PBIP Studio and the procedures step by step, see [docs/install.md](docs/install.md). To install the stored procedures from Snowflake alone, with no local Python, see [Usage → As a Snowflake stored procedure](docs/usage.md#as-a-snowflake-stored-procedure). Once installed, one `CALL` returns a time-limited download link to the zipped project:

```sql
CALL EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW('MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW', 'directQuery');
```

![CALL EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW returning a presigned zip download URL](docs/quickstart/assets/stored-procedure-zip-result.png)

## Why this exists

A Snowflake Semantic View cannot be a Power BI DirectQuery target directly: `SELECT metric FROM <semantic_view>` and any subquery wrap of one both fail; `SEMANTIC_VIEW()`'s SQL surface only accepts `SELECT dim, AGG(metric) FROM <sv> GROUP BY dim`, and Power BI's DirectQuery SQL generator cannot emit `AGG()`. So `pbipgen` treats the semantic view as a **metadata source, not a query target**:

- each Power BI table queries its underlying **base table**: eligible projections use direct Snowflake table navigation, while projections that require SQL retain a fold-enabled `Value.NativeQuery` partition;
- relationships come from the semantic view's declared `RELATIONSHIP`s (or an OSSIE model's `relationships`); bare join columns exposed under a different semantic-view name resolve to that declared Power BI column, while composite or genuinely undeclared keys use a synthesised single-column surrogate (Power BI has no composite relationships);
- metrics become DAX measures, translated from the semantic view's SQL expressions by a **bounded whitelist translator** that refuses, loudly and by name, anything it cannot faithfully translate; it never emits a best-effort guess. A translator that approximates an unfamiliar expression produces a model that loads, refreshes, and silently reports the wrong number, which is the one failure mode this project cannot have. In DirectQuery, the generator also pushes multiplication inside DirectQuery aggregates into Snowflake, to avoid a Fabric fold defect ([details](docs/known-limitations.md#multiplication-operand-order-2019)).

The output is a complete, plain-text PBIP project; `<name>.pbip` + `<name>.SemanticModel/` (TMDL) + `<name>.Report/` (PBIR, one blank page, no visuals); openable directly in Power BI Desktop, committable to Git, and mergeable through Fabric Git integration.

## Generated report

The `.Report/` item is intentionally minimal: one blank page, no visuals. A visual requires a binding that names an Entity and Property matching the TMDL exactly, and the translator legitimately refuses some measures (`ROW_NUMBER`, a subquery or a `FOLLOWING` window frame, for example); shipping a plausible-but-wrong binding for one of those would fail inside Desktop with no file or line at all, the exact failure class this project exists to avoid. The report exists so the project opens in Desktop and the Fields pane proves the dataset binding resolved; building out visuals is out of scope.

## PBIP Studio app

[`apps/snowsight-pbip/`](apps/snowsight-pbip/README.md) is a Snowflake App Runtime app that wraps the
stored procedures: browse your semantic views, preview diagnostics, download a PBIP, publish to
Fabric with a republish diff and history, and manage [bidirectional sync](docs/sync.md) jobs. It is
**experimental**.

![PBIP Studio home page with the semantic view tree and the three-step overview](apps/snowsight-pbip/docs/screenshots/01-home.png)

![Deliver step with the Download PBIP and Publish to Fabric actions](apps/snowsight-pbip/docs/screenshots/05-deliver.png)

## Documentation

| Doc                                                               | What it covers                                                                                                                                                        |
| ----------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [Quickstart](docs/quickstart/pbip-from-snowflake-semantic-view.md) | an end-to-end walkthrough, from a new semantic view to Power BI Desktop                                                                                               |
| [Usage](docs/usage.md)                                             | every entry point: CLI, `--merge-into`, CI, `pbipgen publish` and service-principal setup, the `pbipgen.yml` overlay, the stored procedures, OSSIE, the library |
| [Known limitations](docs/known-limitations.md)                     | what the generator cannot do, per storage mode, with the diagnostic that reports it, and the Fabric DirectQuery defects it works around                               |
| [Diagnostics](docs/diagnostics.md)                                 | every `PBIGEN###` code                                                                                                                                              |
| [Troubleshooting](docs/troubleshooting.md)                         | errors from the generator, Power BI Desktop and Fabric, then PBIP Studio and sync                                                                                     |
| [Bidirectional sync](docs/sync.md)                                 | keeping a semantic view and a published model in step: roles, policy, notifications                                                                                   |
| [Architecture](docs/architecture.md)                               | a contributor's map of the pipeline, the front doors and the sync engine                                                                                              |
| [PBIP Studio](apps/snowsight-pbip/README.md)                       | deploying and using the app; its design is in [apps/snowsight-pbip/docs/architecture.md](apps/snowsight-pbip/docs/architecture.md)                                     |

## Repository layout

| path                                      | purpose                                                                                                                                                 |
| ----------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `pbipgen/adapters/snowflake/`           | `DESCRIBE SEMANTIC VIEW` → IR, plus live session/query helpers                                                                                       |
| `pbipgen/adapters/ossie/`               | Apache OSSIE YAML → the same IR, plus the vendored 0.2 and 0.3 OSSIE schemas                                                                           |
| `pbipgen/ir/`                           | the frozen intermediate representation and its invariants                                                                                               |
| `pbipgen/config.py`                     | the `pbipgen.yml` overlay and its schema, `config.schema.json`                                                                                      |
| `pbipgen/passes/`                       | relationship/measure/storage refinement, in a fixed dependency order                                                                                    |
| `pbipgen/translate/`                    | the bounded SQL → DAX translator, and the Snowflake/OSSIE → Power BI type map                                                                         |
| `pbipgen/serialize/`                    | IR → TMDL / PBIR / `.pbip` project text                                                                                                              |
| `pbipgen/merge/`                        | `generate --merge-into` and `pbipgen diff`: a block-level TMDL reader and the ownership rules over `.pbipgen/manifest.json`                       |
| `pbipgen/publish/`                      | `pbipgen publish`: the Fabric REST client, connection binding, refresh, and the merge against the service's definition                                |
| `pbipgen/sync/`                         | the bidirectional sync engine: three-way merge, policy, equivalence probes, review queue                                                                |
| `pbipgen/sproc/`                        | the stored-procedure handlers: `handler.py` for export, preview and publish planning, `sync_handler.py` for sync                                    |
| `pbipgen/diagnostics.py`, `report.py` | the stable `PBIGEN###` catalogue, rendered as text, JSON or SARIF 2.1.0                                                                               |
| `pbipgen/genctx.py`                     | the single source of every id/timestamp; deterministic by construction                                                                                  |
| `pbipgen/cli.py`                        | the `pbipgen describe\|generate\|validate\|diff\|publish` command-line front end                                                                          |
| `sql/install.sql`                       | the export procedures: `EXECUTE IMMEDIATE FROM` a Git repository tag, from PyPI, or via `tools/deploy_sproc.py`                                     |
| `sql/sync.sql`                          | the sync procedures, state tables and roles                                                                                                             |
| `apps/snowsight-pbip/`                  | PBIP Studio, the Snowflake App Runtime app                                                                                                              |
| `skills/`                               | agent skills: the `pbipgen` skill for installing, using and troubleshooting every path                                                                  |
| `tools/deploy_sproc.py`                 | runs `sql/install.sql` against a checkout through `snow sql`, uploading this `pbipgen/`                                                             |
| `examples/corpus/`                      | a sample `DESCRIBE SEMANTIC VIEW` capture of a TPC-H view (metadata only, no rows) for `pbipgen validate` with no connection                           |
| `action.yml`, `examples/ci/`          | the composite GitHub Action, and GitHub Actions, Azure DevOps and dbt workflows that use it                                                             |
| `examples/`                             | a complete Apache OSSIE document and the project generated from it                                                                                      |
| `docs/`                                 | the documentation listed above                                                                                                                          |
