# Usage

Every way to run `pbipgen`: the CLI, regeneration into an edited project, CI, publishing to
Fabric, the `pbipgen.yml` overlay, the Snowflake stored procedures, OSSIE input and the Python
library. For a guided first run, start with the
[quickstart](quickstart/pbip-from-snowflake-semantic-view.md); for what can go wrong, see
[troubleshooting](troubleshooting.md).

## Installation

To install PBIP Studio and the procedures on a Snowflake account, follow [install.md](install.md).

`pbipgen` is not yet on PyPI; install it from a clone. Requires Python ≥3.11.

```bash
git clone https://github.com/Snowflake-Labs/pbip-generator.git
cd pbip-generator
python -m venv .venv
source .venv/bin/activate        # macOS/Linux
.venv\Scripts\activate           # Windows
pip install -e .
pbipgen validate examples/corpus/full_order_chain.json   # verify the install
```

This installation supports the library over caller-supplied metadata and the offline `pbipgen validate` command. The live `pbipgen describe` and `pbipgen generate` commands open a Snowpark session, so install the `snowflake` extra before using them:

```bash
pip install -e ".[snowflake]"    # after the first PyPI release: pip install "pbipgen[snowflake]"
```

Contributors need the `dev` extra: `pip install -e ".[dev]"`. `tools/deploy_sproc.py` needs only
Python and the `snow` CLI.

## As a CLI

```bash
pbipgen describe MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW --connection default
pbipgen generate MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW --connection default \
    --output-dir out --warehouse XSMALL
pbipgen validate examples/corpus/full_order_chain.json   # offline, no connection needed
pbipgen validate examples/tpch_semantic_model.yaml      # an OSSIE file, also offline
```

`--connection` names a profile in your Snowflake `connections.toml` (the one `snow connection add`
writes). `--mode` picks the storage mode: `directQuery` (the default), `import`, `dual` or
`composite`.

Diagnostics go to stderr as text by default. `--diagnostics-format json` writes one object per diagnostic, and `--diagnostics-format sarif` writes SARIF 2.1.0 for GitHub code scanning or the Azure DevOps SARIF viewer. Add `--diagnostics-output <file>` to write the document to a file instead. A SARIF result is anchored to `--diagnostics-anchor` (default: the `--config` file, or the fixture for `validate`), with the semantic-view object as its logical location:

```bash
pbipgen validate examples/corpus/full_order_chain.json \
    --diagnostics-format sarif --diagnostics-output pbipgen.sarif
```

`validate` exits 0 when the model is structurally valid, even if some metrics were refused: a refusal is the translator working as designed. Add `--fail-on error` (or `--fail-on warning`) to `validate`, `describe` or `generate` to exit 1 whenever a diagnostic at that severity is reported, so a CI job fails on a metric pbipgen cannot translate. A failing exit code is never softened. Every code is listed in [diagnostics.md](diagnostics.md).

## Regenerating into an existing project

`--merge-into <dir>` regenerates over a project that people have since edited, instead of `--output-dir`, which writes a fresh one:

```bash
pbipgen generate MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW --warehouse XSMALL --merge-into out
pbipgen diff before/ out/        # exit 1 if they differ; one line per object, for a PR comment
```

Every generation writes `.pbipgen/manifest.json`, which lists the objects pbipgen wrote and a hash of each. Commit it with the project: a merge uses it to tell pbipgen's objects from yours.

- A generated object is regenerated. If it no longer matches its hash, someone edited it by hand (`PBIGEN114`). The edit is overwritten, or with `--respect-edits` it is kept and pbipgen stops managing that object.
- A generated object the view no longer declares is removed (`PBIGEN110`), or kept with `--keep-orphans` (`PBIGEN111`).
- Anything else, such as your own measures, roles, tables and relationships, is kept byte-for-byte. A measure you add to a generated table stays in it, ahead of the partition.
- The report is created on the first generation and never touched again.

The merge refuses, and writes nothing, when one of your objects refers to something that would be removed (`PBIGEN112`), or has the same name as a newly generated object (`PBIGEN113`). Without a manifest, ownership is decided from pbipgen's deterministic lineage tags (`PBIGEN115`), and hand edits to generated objects cannot be detected.

## In CI

The repository is also a GitHub Action. On a pull request it regenerates each view into the
committed project with `--merge-into`, posts `pbipgen diff` as a single, updated PR comment, and
uploads the diagnostics to code scanning, so a refused metric is annotated on the PR:

```yaml
- uses: Snowflake-Labs/pbip-generator@v2.0.0
  with:
    semantic-views: |
      ANALYTICS.SALES.ORDERS_SV
    warehouse: REPORTING_WH
    storage-mode: composite
    snowflake-account: ${{ secrets.SNOWFLAKE_ACCOUNT }}
    snowflake-user: ${{ secrets.SNOWFLAKE_USER }}
    snowflake-private-key: ${{ secrets.SNOWFLAKE_PRIVATE_KEY }}
```

The tag is also the pbipgen version installed. For supply-chain safety, pin the release's commit
SHA instead (`@<sha> # v2.0.0`), as this repository does for every action it uses.

Snowflake auth is key-pair; for any other authenticator, pass a whole `connections.toml` as
`snowflake-connections-toml`. `fixtures:` validates captured views and OSSIE files with no
connection at all. Every input is listed in [`action.yml`](../action.yml). [`examples/ci/`](../examples/ci/)
has complete workflows: PR validation, offline validation, a nightly refresh that opens a PR, publishing to Fabric on merge, Azure
DevOps, and a [dbt recipe](../examples/ci/dbt/README.md) that regenerates the semantic views a
`dbt build` materialized.

## Publishing to a Fabric workspace

`pbipgen publish` sends a generated project's semantic model to a Fabric (or Premium Per User) workspace through the Fabric REST API, binds it to a Snowflake connection, and optionally refreshes it:

```bash
export PBIPGEN_PBI_TENANT_ID=... PBIPGEN_PBI_CLIENT_ID=... PBIPGEN_PBI_CLIENT_SECRET=...
pbipgen publish out --workspace "Sales Analytics" --dry-run   # what would be sent
pbipgen publish out --workspace "Sales Analytics" --refresh
```

- **Auth** is a service principal from the three `PBIPGEN_PBI_*` variables, or `--auth azure-cli` to use the signed-in `az` account. Secrets and tokens are redacted from every message pbipgen prints.
- **Republishing merges.** If the model already exists, pbipgen fetches its definition and merges into it with the same rules as `--merge-into`, so measures, roles and other objects added in the service survive. What pbipgen sent is recorded in `.pbipgen/published.json` in the project, per workspace; commit it. Without that record (`PBIGEN138`), only objects that the service and the project both define are treated as pbipgen's.
- **Binding** picks the workspace's shareable Snowflake connection whose server and warehouse match the model's source, or the one named by `--connection-id`. `--no-bind` skips it.
- Failures carry a `PBIGEN130`-`PBIGEN137` code and the service's own message; the fix for each is in [troubleshooting](troubleshooting.md). Only the semantic model is published; open the report in Desktop to publish it.

### Setting up a service principal

A one-time setup, done by someone with Entra ID and Power BI admin rights:

1. **Register an app.** In the Azure portal, under Entra ID → App registrations, register a new
   app. Note the **Tenant ID** and **Application (client) ID**, then create a client secret under
   Certificates & secrets and note the secret's **value** (not its ID).
2. **Allow service principals in the tenant.** In the Power BI Admin portal → Tenant settings →
   Developer settings, enable **Allow service principals to use Power BI APIs**, scoped to a
   security group that contains the app.
3. **Grant workspace access.** Add the app to the target workspace as a **Contributor** or higher.
   The workspace must be on Fabric, Premium or Premium Per User capacity.
4. **Set the environment.** `PBIPGEN_PBI_TENANT_ID`, `PBIPGEN_PBI_CLIENT_ID`, and
   `PBIPGEN_PBI_CLIENT_SECRET` set to the secret's *value*; a secret ID is not a usable credential.
5. **Create the Snowflake connection** (once per workspace). In the Fabric service, open Settings →
   Manage connections and gateways → Connections → New, choose Snowflake, and set **Server** and
   **Warehouse** to exactly the values the model was generated with (`account.snowflakecomputing.com`
   and `--warehouse`). Binding requires exactly one matching connection: none or several is refused
   (`PBIGEN134`) rather than guessed, because binding to the wrong account would return wrong
   numbers instead of failing. The Snowflake credential lives only in that connection; pbipgen never
   handles it.

Without step 5, or with `--no-bind`, the published model has no credential and a refresh or query
fails with `DMTS_DatasourceHasNoCredentialError`.

## Steering generation with `pbipgen.yml`

An optional overlay file steers generation without hand-editing the output. Pass it with `--config` to `describe`, `generate` or `validate`, or as the stored procedures' optional last argument, a `VARIANT`:

```yaml
version: 1
storage:
  tables: {ORDERS: import, "*": dual}   # per-table storage mode, over the model-wide --mode
display_folders:
  policy: by-kind            # the default; `none` leaves every measure at the root
  measures: {"ORDERS.MARGIN*": Profitability}
  columns: {"*.SHIP_*": Shipping}
hierarchies:
  - {table: ORDERS, name: Geography, levels: [REGION, STATE, CITY]}
formats: {"ORDERS.*_SHARE": "0.0%"}
currency: {code: GBP, tokens: [SALES, REVENUE]}
role_playing: {duplicate: [DATE_DIM]}   # one copy of DATE_DIM per further role (PBIGEN044)
```

Object patterns are `TABLE.NAME` or a bare `NAME`, with globs, matched case-insensitively; the first listed pattern wins. Without an overlay, or with `policy: by-kind`, display folders come from what each measure *is*, never from its name: generated `<COL>_SUM` measures go in **Fact sums**, window metrics in **Time intelligence**, and median, standard deviation, variance and percentile metrics in **Statistics**. Declared metrics otherwise stay at the root. A `DATE` dimension whose view also declares `YEAR(…)`, `QUARTER(…)` or `MONTH(…)` dimensions over the same column gets a `<D> Hierarchy` drill path (`PBIGEN123`); nothing is inferred from column names. A table whose primary key is a single `DATE` column is marked as a date table (`PBIGEN124`). An overlay hierarchy whose name is already a column or measure is refused (`PBIGEN125`).

`--mode composite` is Microsoft's recommended star pattern: every table on the *one* side of a relationship becomes Dual and every other table DirectQuery, listed in an INFO `PBIGEN086`; the overlay's `storage.tables` still overrides any table. A relationship between an Import table and a DirectQuery table is a limited relationship in Power BI (no referential integrity, slower joins), which only per-table overrides can produce. It is refused as a configuration error (`PBIGEN085`) unless the overlay sets `storage.allow_limited_relationships: true`, which turns it into a warning.

A measure's format string is, in order: the overlay's `formats`; a `[pbipgen:format=…]` directive in the metric's `COMMENT` (removed from the description); the shape of the emitted DAX, where a `DIVIDE` of a measure by itself under fewer filters, or `RATIO_TO_REPORT`, is `0.0%` and a count is `#,0`; the overlay's `currency`, only for a measure whose name contains one of its `tokens`; and last the declared type, `#,0` at scale 0 and up to two decimals otherwise. Names are never read for meaning, so `100 * DIVIDE(…)` or a `_PCT` suffix is not a percent. Every inferred format is listed per table in an INFO `PBIGEN122`.

The overlay's schema is [`pbipgen/config.schema.json`](../pbipgen/config.schema.json). A file that does not fit it is refused with [`PBIGEN120`](diagnostics.md), and an entry that names a table, column or measure the model does not have is refused with [`PBIGEN121`](diagnostics.md). None of these produces output, so a typo is never a silent no-op.

## As a Snowflake stored procedure

### Installing

> **Note:** `sql/` is not part of the Python wheel (the wheel contains only the `pbipgen` package). The install script is read from a git tag with `EXECUTE IMMEDIATE FROM`, or from a clone with `tools/deploy_sproc.py`.

Installing the stored procedures is a one-time step. From Snowflake alone, with no local Python, point a Git repository object at this project and run [`sql/install.sql`](../sql/install.sql) from a tagged release:

```sql
CREATE API INTEGRATION IF NOT EXISTS PBIPGEN_GIT
  API_PROVIDER = git_https_api
  API_ALLOWED_PREFIXES = ('https://github.com/Snowflake-Labs/')
  ENABLED = TRUE;
CREATE GIT REPOSITORY IF NOT EXISTS MYDB.MYSCHEMA.PBIPGEN_REPO
  API_INTEGRATION = PBIPGEN_GIT
  ORIGIN = 'https://github.com/Snowflake-Labs/pbip-generator.git';
EXECUTE IMMEDIATE FROM @MYDB.MYSCHEMA.PBIPGEN_REPO/tags/v2.0.0/sql/install.sql
  USING (database_name => 'MYDB', schema_name => 'MYSCHEMA', source => 'git',
         repo => 'MYDB.MYSCHEMA.PBIPGEN_REPO', ref => 'tags/v2.0.0');
```

The script cannot create the repository it is read from, hence the first two statements (the API integration needs a role with `CREATE INTEGRATION`). It creates two stages, the publish-record table and all seven procedures, importing `pbipgen/` from the repository at that tag. Once a release is on PyPI, `source => 'pypi', version => '2.0.0'` installs it instead, through Snowflake's shared PyPI repository (the caller needs the `SNOWFLAKE.PYPI_REPOSITORY_USER` database role). The procedures run `EXECUTE AS CALLER`, so `DESCRIBE SEMANTIC VIEW` sees exactly what the calling role can see; grant `USAGE` on the procedures, and `READ` on the `PBIPGEN_EXPORTS` stage for the zip URL kinds, to the roles that should export.

From a checkout, `tools/deploy_sproc.py` runs the same script through `snow sql`, with this checkout's `pbipgen/` uploaded to the stage. It needs no Python packages, and any `snow` connection works, key-pair `private_key_path` included:

```bash
snow connection add            # or reuse an existing named connection
python tools/deploy_sproc.py --connection default --database MYDB --schema MYSCHEMA
```

`--role` runs it as a role other than the connection's own, such as the role that owns the schema.

It creates one procedure per `--kind` (`tmdl`, the default; `pbip`, `tmdl-zip-url`, `pbip-zip-url`, `preview`, `plan`, `rehash`, or `all`), and `--procedure-name` overrides the name of one.

### The procedures

| `--kind` | Procedure | Returns |
| --- | --- | --- |
| `tmdl` | `EXPORT_TMDL_FROM_SEMANTIC_VIEW(view, mode, config)` | `OBJECT` of `<name>.SemanticModel/`-relative path → file text |
| `pbip` | `EXPORT_PBIP_FROM_SEMANTIC_VIEW(view, mode, config)` | `OBJECT` of path → file text for the whole project, report included |
| `tmdl-zip-url` | `EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW(view, mode, expiration, config)` | presigned URL of a zip of the `tmdl` output (`STRING`) |
| `pbip-zip-url` | `EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(view, mode, expiration, config)` | presigned URL of a zip of the `pbip` output (`STRING`) |
| `preview` | `PREVIEW_PBIP_FROM_SEMANTIC_VIEW(view, mode, config)` | a dry run: file list, diagnostics and connection partitions |
| `plan` | `PLAN_FABRIC_PUBLISH(view, workspace, service_definition, record, model_name, mode, keep_orphans, respect_edits, config)` | the merge-aware Fabric publish plan, computed with no egress |
| `rehash` | `REHASH_FABRIC_RECORD(manifest, published_definition, model_name)` | the ownership record to store after a Fabric publish |

`preview`, `plan` and `rehash` exist for [PBIP Studio](../apps/snowsight-pbip/README.md), which does the Fabric calls itself; the export procedures are the ones to call by hand:

```sql
CALL EXPORT_TMDL_ZIP_URL_FROM_SEMANTIC_VIEW('MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW', 'directQuery', 3600);
CALL EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW('MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW', 'directQuery', 3600);
```

The handlers in `pbipgen/sproc/handler.py` run `DESCRIBE SEMANTIC VIEW` via a live Snowpark session, given a view name and a storage mode. The second argument to every export procedure is the storage mode -- `import`, `directQuery`, `dual`, or `composite`, the same values accepted by the CLI's `--mode`, default `directQuery` -- and an unrecognized value raises a `ValueError` from the procedure. The last argument, also optional, is a `pbipgen.yml` overlay as a `VARIANT` (`PARSE_JSON('{"version": 1, ...}')`). The `tmdl`/`pbip` kinds return an `OBJECT` of path → file text: the `tmdl` kind (recommended) returns only the `<name>.SemanticModel/`-relative files (no `<name>.pbip`, no `<name>.Report/`), the closer analogue to `SYSTEM$EXPORT_TDS_FROM_SEMANTIC_VIEW`'s single-artifact return, for callers that only need the semantic model. The `pbip` kind includes report scaffolding and is intended only for callers that need a complete PBIP project.

The zip URL kinds wrap the two above: same underlying tree, but zipped in memory, uploaded to the `PBIPGEN_EXPORTS` stage, and returned as a presigned, time-limited download URL instead of an `OBJECT`; opening the URL in a browser downloads a real `.zip`, no decode step required. The third argument is the URL's expiration in seconds, default 3600 and at most 604800 for an internal stage. See the quickstart's ["Getting a one-click download link"](quickstart/pbip-from-snowflake-semantic-view.md#getting-a-one-click-download-link) for the full walkthrough.

Every procedure runs on `RUNTIME_VERSION=3.11` with `sqlglot` and `pyyaml` from Snowflake's Anaconda channel. The bidirectional sync procedures are installed separately, by `sql/sync.sql`; see [sync.md](sync.md).

## From an Apache OSSIE model

pbipgen reads [Apache OSSIE](https://github.com/apache/ossie) `0.3.0.dev0` models, and still
reads `0.2.x` (converted to the 0.3 shape first, with a `PBIGEN075` warning to re-export). It
only reads; nothing writes OSSIE back out.

```bash
pbipgen validate examples/tpch_semantic_model.yaml      # offline: diagnostics only
pbipgen generate --ossie examples/tpch_semantic_model.yaml \
    --server myorg-acct.snowflakecomputing.com --warehouse XSMALL --output-dir out/tpch
```

`generate --ossie FILE` replaces the `DB.SCHEMA.VIEW` argument (give exactly one) and opens no
Snowflake connection. `--server`/`--account` and `--warehouse` are still required, because the
generated M sources query the datasets' `source:` tables in Snowflake. `--merge-into`, `--mode`,
`--config`, `--allow-approximate` and `--fail-on` behave as they do for a semantic view.

What a 0.3 document maps onto:

| OSSIE | Power BI |
| --- | --- |
| a dataset | a table over its `source` relation |
| a field | a column; `primary_key` and `unique_keys` (each must name fields, else `PBIGEN079`) verify a relationship's one side |
| a model-scoped metric | a measure, homed on the table its references reach |
| a dataset-scoped metric | a measure on that dataset's table; unqualified names are its fields, `source.<column>` reaches the physical relation (a hidden column is added if no field exposes it, `PBIGEN078`) |
| `AGG(dataset.metric)` | a reference to that measure, `[METRIC]`; anything else in `AGG(...)` is `PBIGEN076`, and `AGG(source.measure)` is `PBIGEN077` |
| `expression.sql` (`OSSIE_SQL_2026`) | DAX with the same meaning: `/` is true division (`DIVIDE`), `ROUND` sends ties away from zero, `TRUNC(x / y, 0)` is integer division. `SELECT`, subqueries, set operations and windows are refused (`PBIGEN066`) |
| `dialects` | `SNOWFLAKE` first, then `sql`, then `OSSIE_SQL_2026`, `DATABRICKS`, `BIGQUERY`, and `DAX` for metrics. Any other dialect, and `ANSI_SQL` in a 0.3 document, is `PBIGEN066` |
| `nonportable_extensions` | kept in `.pbipgen/extensions.json`. A `POWER_BI` entry's `format_string`, `display_folder`, and on fields `is_hidden` and `sort_by_column`, are also applied; other vendors are `PBIGEN074` |
| `ai_context` | `synonyms` become Q&A linguistic metadata in `definition/cultures/<culture>.tmdl`; `instructions` (or a bare string) fill a missing description; the value as written is also kept in the sidecar |

Or from Python:

```python
from pathlib import Path

from pbipgen.adapters.ossie.reader import load_ossie_file
from pbipgen.passes.build import build
from pbipgen.serialize.pbip import create_pbip

model = build(load_ossie_file("examples/tpch_semantic_model.yaml"))
create_pbip(model, output_dir=Path("out"), account="myorg-acct", warehouse="XSMALL")
```

See `examples/tpch_semantic_model.yaml` for a complete, valid OSSIE document, and
[diagnostics.md](diagnostics.md) for every code above.

## As a library

The CLI and the stored procedures are the supported interfaces. The Python API is not stable: `pbipgen` exports only `__version__` at the top level, and module internals may change between releases.

```python
from pathlib import Path

from pbipgen.adapters.snowflake.describe import extract
from pbipgen.passes.build import build
from pbipgen.serialize.pbip import create_pbip

model = build(extract(rows, view_fqn="MY_DB.MY_SCHEMA.MY_SEMANTIC_VIEW"))
create_pbip(model, output_dir=Path("out"), account="myorg-acct", warehouse="XSMALL")
```

`rows` is the row set from `DESCRIBE SEMANTIC VIEW <view_fqn>`, however it was obtained (Snowflake Python connector, a stored procedure, `snow sql`, etc.); the library does not execute SQL itself except through the explicit session helpers in `adapters/snowflake/session.py`.
