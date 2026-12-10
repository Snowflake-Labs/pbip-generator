id: pbip-from-snowflake-semantic-view
summary: Create a Snowflake Semantic View, generate a Power BI project with pbipgen, and publish it to Microsoft Fabric.
categories: getting-started, powerbi, semantic-views
environments: web
status: Published
language: en
feedback link: https://github.com/Snowflake-Labs/pbip-generator/issues
tags: Getting Started, Power BI, Semantic Views, pbipgen
authors: pbipgen maintainers

<!-- ------------------------ -->

## Overview

`pbipgen` exports a Snowflake Semantic View as a **Power BI Project** (`.pbip` + TMDL); a complete, plain-text Power BI model you can open in Desktop, commit to Git, and publish to Microsoft Fabric, without ever modeling by hand in Desktop.

This quickstart builds one example; `TPCH_ORDER_REVENUE_MODEL`, a two-table star schema over `SNOWFLAKE_SAMPLE_DATA.TPCH_SF1`'s `LINEITEM` and `ORDERS` tables; from scratch, end to end:

- create the semantic view in Snowflake and capture its `AGG()` result as a ground truth;
- generate a Power BI project from it with `pbipgen`;
- open the project in Power BI Desktop and build a chart;
- publish it to Fabric, first by hand, then automated with `pbipgen publish` and a service principal;
- confirm the deployed model's DAX matches the Snowflake `AGG()` ground truth.

`SNOWFLAKE_SAMPLE_DATA` ships with every Snowflake account at no cost, and `TPCH_SF1` is the 1 GB scale factor; every query in this guide finishes in seconds on an `XSMALL` warehouse.

### What you'll need

- A Snowflake account with access to `SNOWFLAKE_SAMPLE_DATA` and a warehouse to run queries (any size; `XSMALL` is enough).
- The [Snowflake CLI](https://docs.snowflake.com/en/developer-guide/snowflake-cli/index) (`snow`), with a connection configured; this guide calls it `default` throughout.
- Python 3.11+ and [Power BI Desktop](https://learn.microsoft.com/power-bi/fundamentals/desktop-get-the-desktop-app) (Windows only).
- For the Fabric publishing steps: a Fabric, Premium, or Power BI Premium Per User workspace.

### What you'll learn

- How a Snowflake Semantic View's `AGG()` metrics become Power BI DAX measures, and why the semantic view itself is never the Power BI query target.
- How to generate, inspect, and open a `.pbip` project with `pbipgen`.
- Two ways to get a generated project into Fabric; a manual Desktop publish, and an automated `pbipgen publish` through the Fabric REST API; and why both need a one-time connection setup.
- Where the generator's translator draws the line, and what it does instead of guessing when an expression falls outside that line.

<!-- ------------------------ -->

## Set up your environment

`pbipgen` is not yet on PyPI, so clone this repository and install it with its development extras, which pull in the Snowflake connector used by `pbipgen describe`/`generate` against a
live connection:

```bash
git clone <repo-url> && cd pbip-generator
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
source .venv/bin/activate
pip install -e ".[dev]"                              # or: uv pip install -e ".[dev]"
```

If activation reports a missing interpreter, the existing `.venv` was created with a Python that has moved or been removed. Delete only that local virtual environment, recreate it with the three
commands above, and leave source files and generated projects untouched.

Confirm the CLI is on your `PATH` and talking to the right package:

```bash
pbipgen --help
```

Confirm your Snowflake CLI connection works and can see the sample data:

```bash
snow sql -c default -q "SELECT COUNT(*) FROM SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM"
```

That query should return `6001215`; the fixed row count of the SF1 `LINEITEM` table. If it errors instead, fix the connection before continuing; every later step in this guide depends on
it.

<!-- ------------------------ -->

## Create a semantic view and capture the AGG() oracle

Run the following in a database and schema you can create objects in (a scratch schema is fine; this guide uses `TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS`. This is `examples/tpch_semantic_model.sql`, verbatim:

```sql
-- Snowflake Semantic View equivalent of examples/tpch_semantic_model.yaml.
-- Run this in the database and schema where TPCH_ORDER_REVENUE_MODEL should be created.

CREATE OR REPLACE SEMANTIC VIEW TPCH_ORDER_REVENUE_MODEL
    TABLES (
        LINEITEM AS SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.LINEITEM
            PRIMARY KEY (L_ORDERKEY, L_LINENUMBER),
        ORDERS AS SNOWFLAKE_SAMPLE_DATA.TPCH_SF1.ORDERS
            PRIMARY KEY (O_ORDERKEY)
    )
    RELATIONSHIPS (
        LINEITEM_TO_ORDERS AS LINEITEM (L_ORDERKEY) REFERENCES ORDERS
    )
    FACTS (
        LINEITEM.L_ORDERKEY AS LINEITEM.L_ORDERKEY,
        LINEITEM.L_LINENUMBER AS LINEITEM.L_LINENUMBER,
        LINEITEM.L_QUANTITY AS LINEITEM.L_QUANTITY,
        LINEITEM.L_EXTENDEDPRICE AS LINEITEM.L_EXTENDEDPRICE,
        LINEITEM.L_DISCOUNT AS LINEITEM.L_DISCOUNT
    )
    DIMENSIONS (
        LINEITEM.L_SHIPMODE AS LINEITEM.L_SHIPMODE,
        LINEITEM.L_RETURNFLAG AS LINEITEM.L_RETURNFLAG,
        LINEITEM.L_SHIPDATE AS LINEITEM.L_SHIPDATE,
        ORDERS.O_ORDERKEY AS ORDERS.O_ORDERKEY,
        ORDERS.O_ORDERDATE AS ORDERS.O_ORDERDATE,
        ORDERS.O_ORDERSTATUS AS ORDERS.O_ORDERSTATUS
    )
    METRICS (
        LINEITEM.GROSS_REVENUE AS SUM(LINEITEM.L_EXTENDEDPRICE)
            COMMENT = 'Total extended price across line items, before discount.',
        LINEITEM.TOTAL_REVENUE AS
            SUM(LINEITEM.L_EXTENDEDPRICE * (1 - LINEITEM.L_DISCOUNT))
            COMMENT = 'Total revenue across line items, net of discount.',
        DISCOUNT_RATE_PCT AS
            DIV0NULL(LINEITEM.TOTAL_REVENUE, LINEITEM.GROSS_REVENUE) * 100
            COMMENT = 'Net revenue as a percentage of gross revenue.'
    )
    COMMENT = 'TPC-H order-revenue example equivalent to examples/tpch_semantic_model.yaml.';
```

![image](assets/semantic-view-created.png)

Three metrics, on purpose: `GROSS_REVENUE` is a plain `SUM`; `TOTAL_REVENUE` sums an arithmetic expression, not a bare column, so it exercises a different DAX shape once generated;
`DISCOUNT_RATE_PCT` references the other two metrics rather than a column at all. `O_ORDERKEY`is a dimension despite its numeric storage type: it identifies an order and is useful for
grouping and filtering, but summing order identifiers has no business meaning.

Now capture the number every later step gets compared against; the semantic view's own grand-total answer, using `AGG()`, the only aggregation function Snowflake lets you call against a semantic view directly:

```sql
SELECT AGG(TOTAL_REVENUE) AS VALUE FROM TPCH_ORDER_REVENUE_MODEL;
```

![image](assets/agg-total-revenue-oracle.png)

<!-- ------------------------ -->

## Describe the semantic view

`pbipgen describe` runs `DESCRIBE SEMANTIC VIEW` against a live connection and prints what the generator sees, without writing any files; useful for a quick sanity check before generating a
full project:

```bash
pbipgen describe TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL --connection default
```

Before the JSON, `describe` prints one line per diagnostic it raised while inspecting the view:

```
[PBIGEN050] INFO LINEITEM._PBI_EXPR_<hash>: metric TOTAL_REVENUE multiplies operands inside an aggregate on DirectQuery table 'LINEITEM'; the multiplication was pushed into a native SQL computed column instead of DAX, to avoid a confirmed Fabric DirectQuery fold defect
[PBIGEN090] INFO LINEITEM: table keeps its native-query partition because column _PBI_EXPR_<hash> is not a bare passthrough or a whitelisted expression, so direct table navigation cannot express it
[PBIGEN082] WARNING LINEITEM -> ORDERS: this relationship joins on LINEITEM.L_ORDERKEY, a computed column; under DirectQuery the join expression is embedded into every generated source query and commonly prevents index use
```

then the JSON summary:

```json
{
  "name": "TPCH_ORDER_REVENUE_MODEL",
  "source_fqn": "TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL",
  "tables": ["LINEITEM", "ORDERS"],
  "relationships": 1,
  "measures": ["GROSS_REVENUE", "TOTAL_REVENUE", "DISCOUNT_RATE_PCT"],
  "diagnostics": 3,
  "errors": 0
}
```

Two things worth noticing:

- **`O_ORDERKEY_SUM` does not exist.** `ORDERS.O_ORDERKEY` is declared as a dimension because it is an identifier, not an aggregatable fact. Its physical numeric type does not make `SUM` a
  meaningful operation, and `pbipgen` leaves it as a column with `summarizeBy: none`.
- **`errors: 0`.** A diagnostic is not a failure; `describe`/`generate` still exit `0`; it's the tool telling you what it inferred or generated on your behalf (here: the same DirectQuery
  push-down from the previous section and a performance note about joining on a computed column), so you can check it rather than discover it later.

<!-- ------------------------ -->

## Generate the Power BI project

```bash
pbipgen generate TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL \
    --connection default \
    --output-dir out/tpch_semantic_model \
    --server <account>.snowflakecomputing.com \
    --warehouse XSMALL
```

Replace `<account>.snowflakecomputing.com` with the real Snowflake host your Power BI Desktop connects through; this is the host the generated DirectQuery partitions call
`Snowflake.Databases(...)` against, not just a display value.`pbipgen generate` prints every file it wrote, one per line, followed by the same diagnostics`describe` showed:

```
out/tpch_semantic_model/TPCH_ORDER_REVENUE_MODEL.pbip
out/tpch_semantic_model/TPCH_ORDER_REVENUE_MODEL.Report/...
out/tpch_semantic_model/TPCH_ORDER_REVENUE_MODEL.SemanticModel/...
```

Three top-level items, matching what's committed at `examples/tpch_semantic_model/`:

| item                                        | what it is                                                                          |
| ------------------------------------------- | ----------------------------------------------------------------------------------- |
| `TPCH_ORDER_REVENUE_MODEL.pbip`           | The project file Power BI Desktop opens.                                            |
| `TPCH_ORDER_REVENUE_MODEL.SemanticModel/` | TMDL: tables, columns, measures, relationships.                                     |
| `TPCH_ORDER_REVENUE_MODEL.Report/`        | PBIR: one blank page; a starting point for your own visuals, not a finished report. |

Open `TPCH_ORDER_REVENUE_MODEL.SemanticModel/definition/tables/LINEITEM.tmdl` in any text editor and find the three measures. Each one demonstrates a different corner of the SQL → DAX translator:

```
measure GROSS_REVENUE = SUM('LINEITEM'[L_EXTENDEDPRICE])
measure TOTAL_REVENUE = SUM('LINEITEM'[_PBI_EXPR_<hash>])
measure DISCOUNT_RATE_PCT = 100 * DIVIDE([TOTAL_REVENUE], [GROSS_REVENUE])
```

- `GROSS_REVENUE` stayed a plain `SUM`; DAX's `SUM` accepts a bare column reference, and that's exactly what the semantic view gave it.
- `TOTAL_REVENUE` sums a hidden column, `_PBI_EXPR_<hash>`, not the raw arithmetic expression. DAX's `SUM` cannot take an arithmetic expression as its argument, only `SUM('table'[column])`; but rather than upgrading to a `SUMX` row-by-row iterator, the translator pushes the multiplication (`L_EXTENDEDPRICE * (1 - L_DISCOUNT)`) into the native SQL sent to Snowflake as a hidden computed column, and sums that column instead.
- `DISCOUNT_RATE_PCT` became `100 * DIVIDE(...)`, not `TOTAL_REVENUE / GROSS_REVENUE * 100`. DAX measures never divide with the raw `/` operator here; `DIVIDE()` returns a defined result (usually blank) on a zero denominator, where `/` would error the whole visual.

In `ORDERS.tmdl`, `O_ORDERKEY` remains a regular column with `summarizeBy: none`; no measure is created for it. Power BI models do not require every table to own a measure.

<!-- ------------------------ -->

## Open the project in Power BI Desktop

Open the project generated under `out/tpch_semantic_model`, not the committed`examples/tpch_semantic_model` project. **Note that committed copy deliberately contains `account.snowflakecomputing.com` as a safe placeholder and cannot query your account. Before opening, confirm the generated project contains neither that placeholder nor an unresolved**

Double-click `out/tpch_semantic_model/TPCH_ORDER_REVENUE_MODEL.pbip`, or open it from Power BI Desktop's **File → Open**. Desktop loads the model and shows one blank report page. Open the **Data** pane; check that both tables are there and build a chart:

<!-- screenshot-placeholder: desktop-fields-pane.png -->

### Generate an Import-mode alternative

Regenerate the same view in import mode, into a separate folder so the DirectQuery project stays intact:

```bash
pbipgen generate TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL \
    --connection default \
    --output-dir out/tpch_semantic_model_import \
    --server <account>.snowflakecomputing.com \
    --warehouse XSMALL \
    --mode import
```

The output is nearly identical to the DirectQuery project; same tables, same measures, same`Value.NativeQuery(...)` partition SQL. The one thing that changes per table is the `mode`property inside its partition block:

```
partition LINEITEM = m
	mode: import
```

(`directQuery` in the earlier project, `import` here; `pbipgen/serialize/tmdl.py` is the only place this differs.) One measure shape also differs. The same Snowflake semantic-view metric produces mode-specific DAX:

```dax
-- Import
measure TOTAL_REVENUE =
    SUMX('LINEITEM', 'LINEITEM'[L_EXTENDEDPRICE] * (1 - 'LINEITEM'[L_DISCOUNT]))

-- DirectQuery
measure TOTAL_REVENUE = SUM('LINEITEM'[_PBI_EXPR_<hash>])
```

The Import expression works in VertiPaq and preserves the row-by-row arithmetic from the semantic-view metric. `pbipgen` deliberately does not let that `SUMX` multiplication reach DirectQuery: a confirmed Fabric fold defect can return an incorrect result for this shape, so the DirectQuery pass evaluates the multiplication in Snowflake as the hidden `_PBI_EXPR_<hash>` native-SQL column and emits a plain `SUM` over it.

This is different from `PBIGEN080`. The multiplication pushdown is a targeted rewrite for a known bad DirectQuery execution shape, so generation succeeds with safe equivalent DAX. `PBIGEN080` is the final guard for a generated DAX function outside the reviewed DirectQuery-safe list; in that case generation reports an error rather than handing an unsupported expression to Power BI. Import models skip that DirectQuery-only function gate.

Open `TPCH_ORDER_REVENUE_MODEL.pbip` from the new folder. Unlike the DirectQuery project, this one needs data loaded before it shows anything: **Home → Refresh**, and it must be a **Full **refresh; a `Calculate` refresh only touches calculated columns/tables and never loads Import partition rows, so the model would deploy and look healthy while holding no data.

Once refreshed, build `TOTAL_REVENUE` (a `LINEITEM` measure) broken down by `ORDERS[O_ORDERSTATUS]`. It renders from the imported snapshot without a per-visual fold step.

<!-- screenshot-placeholder: desktop-import-cross-table-chart.png -->

Import runs each native query once at refresh time and loads the result into the in-memory VertiPaq engine. Every DAX query after that, including a cross-table breakdown through model relationships, is answered in-memory rather than relying on DirectQuery folding. See [Cross-table fold (10704)](../known-limitations.md#cross-table-fold-10704) for the fuller writeup. Import-mode results were verified live to match the `AGG()` ground truth, not just to deploy.

The tradeoff: Import is a snapshot, not a live view. New or changed rows in Snowflake won't show up until the next Full refresh; see[`docs/known-limitations.md`](../known-limitations.md) for the complete Import-vs-DirectQuery picture before choosing a mode for your own model.

<!-- ------------------------ -->

<!-- ------------------------ -->

<!-- ------------------------ -->

## Publish to Fabric  (OPTIONAL)

With the project still open in Desktop: **File → Publish → Publish to Power BI**, choose a Fabric or Premium workspace, and publish.

<!-- screenshot-placeholder: fabric-publish-dialog.png -->

The first time any dataset from this Snowflake connection is published to a given workspace, its data source has no bound credential yet, and any visual that queries it will show a credential error rather than data. In the Fabric portal, go to **Settings → Manage connections and gateways → Connections**, and either create a new Snowflake connection or confirm one already exists for this server and warehouse, then bind the dataset to it from the dataset's
settings page.

Once bound, reopen the report in the Fabric portal (or refresh Desktop's connection) and the same `L_SHIPMODE` chart from the previous step should render there too, against live Snowflake data.

<!-- ------------------------ -->

## Automate publishing with a service principal

Publishing by hand doesn't scale past one dataset, and it can't run in CI. `pbipgen publish`
sends the generated semantic model to a Fabric (or Premium Per User) workspace through the Fabric
REST API, using a service principal instead of a signed-in user, binds it to a Snowflake
connection, and optionally refreshes it:

```bash
export PBIPGEN_PBI_TENANT_ID=... PBIPGEN_PBI_CLIENT_ID=... PBIPGEN_PBI_CLIENT_SECRET=...
pbipgen publish out --workspace "<your workspace>" --dry-run   # what would be sent
pbipgen publish out --workspace "<your workspace>" --refresh
```

The service principal needs access to the workspace, and the workspace needs a Snowflake cloud
connection for the server and warehouse the model uses. The
[usage guide](../usage.md#publishing-to-a-fabric-workspace) describes the service-principal setup, authentication, how
republishing merges with edits made in the service, and the options in full.

<!-- ------------------------ -->

## Three other ways to generate a PBIP

Everything above used the CLI against a live Snowflake connection. `pbipgen` has three other entry points to the same pipeline, useful in different situations; as a library (call the pipeline directly if you already have `DESCRIBE SEMANTIC VIEW` rows from somewhere else), from an Apache OSSIE YAML document instead of a live semantic view, and as a Snowflake stored procedure for a fully server-side path with no local Python environment. The [usage guide](../usage.md#as-a-library) has the "as a library" sample; the OSSIE route is the same shape, just with a different reader (or, from the shell, `pbipgen generate --ossie FILE --server ... --warehouse ... --output-dir out`, which opens no Snowflake session):

```python
from pathlib import Path

from pbipgen.adapters.ossie.reader import load_ossie_file
from pbipgen.passes.build import build
from pbipgen.serialize.pbip import create_pbip

model = build(load_ossie_file("examples/tpch_semantic_model.yaml"))
create_pbip(model, output_dir=Path("out"), account="myorg-acct", warehouse="XSMALL")
```

`examples/tpch_semantic_model/` is a complete project generated this OSSIE way, from`examples/tpch_semantic_model.yaml`.

The stored procedures install from Snowflake alone, by running [`sql/install.sql`](../../sql/install.sql) from a Git repository object ([Usage → As a Snowflake stored procedure](../usage.md#as-a-snowflake-stored-procedure) has the three statements), or from this checkout with `tools/deploy_sproc.py`, which needs only Python and the `snow` connection from [Set up your environment](#set-up-your-environment). The recommended way to call them is the one-click download variant below, which returns a presigned URL instead of an `OBJECT` you'd otherwise have to decode yourself; see [the procedures](../usage.md#the-procedures) for all seven and their tradeoffs.

### Getting a one-click download link

Deploy the `-zip-url` variant of either kind. It builds the same output, zips it, uploads the zip to an internal stage, and returns a download URL instead of an `OBJECT`, so calling it takes no Python script and no decode step:

```bash
python tools/deploy_sproc.py --connection default \
    --database TEST_SEMANTIC_VIEWS --schema SEMANTIC_VIEW_TESTS --kind pbip-zip-url
```

```sql
USE DATABASE TEST_SEMANTIC_VIEWS;
USE SCHEMA SEMANTIC_VIEW_TESTS;
CALL EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(
    'TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL', 'directQuery'
);
```

The second argument is the storage mode (`import`, `directQuery`, `dual` or `composite` -- same values as the CLI's `--mode`), and an optional third is the URL's expiration in seconds (default 3600, at most 7 days for an internal stage). Opening the returned URL in a browser downloads a real `.zip`; no worksheet, no copy-paste, no
escaping to worry about.

![image](assets/stored-procedure-zip-result.png)

> aside negative
>
> **The URL is presigned and time-limited, not public.** It's a signed, expiring link scoped to
> one uploaded file; not a permanent or unauthenticated one. Don't treat it as safe to paste into
> a ticket or chat channel if the underlying model's schema is sensitive: anyone who has the link
> before it expires can use it. Re-run the `CALL` for a fresh link once one expires.

Each deployed export lands under `exports/<model name>/<uuid>.zip` on the `PBIPGEN_EXPORTS` stage (separate from the `PBIPGEN_STAGE` the procedure's own code lives on). Nothing expires those files automatically; an admin should periodically purge old exports from that stage.

### Clean up this quickstart

After closing Desktop and removing any test datasets you no longer need, remove only the objects and export files created by this walkthrough. Do not drop shared stages or remove the whole model prefix if it contains other users' exports:

```sql
DROP SEMANTIC VIEW IF EXISTS
  TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.TPCH_ORDER_REVENUE_MODEL;
DROP PROCEDURE IF EXISTS
  TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.EXPORT_PBIP_ZIP_URL_FROM_SEMANTIC_VIEW(VARCHAR, VARCHAR, NUMBER);
LIST @TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.PBIPGEN_EXPORTS/exports/TPCH_ORDER_REVENUE_MODEL;
-- After identifying the exact UUID returned by your CALL:
REMOVE @TEST_SEMANTIC_VIEWS.SEMANTIC_VIEW_TESTS.PBIPGEN_EXPORTS/exports/TPCH_ORDER_REVENUE_MODEL/<uuid>.zip;
```

<!-- ------------------------ -->

## Troubleshooting

Errors from the generator, Power BI Desktop and Fabric, including `ModuleNotFoundError: No module
named 'sqlglot'`, a 10704 fold error, `We cannot convert the value null to type Text` and
`DMTS_DatasourceHasNoCredentialError`, are listed with their fixes in
[troubleshooting](../troubleshooting.md#generator-desktop-and-fabric).

To tell an install problem from a model problem, validate a captured fixture offline first:

```bash
pbipgen validate examples/corpus/full_order_chain.json
```

<!-- ------------------------ -->

## Conclusion

You created a Snowflake Semantic View, generated a complete Power BI project from it with `pbipgen`, opened it in Desktop, saw both a folding chart and a non-folding one, published it to Fabric by hand, and saw how `pbipgen publish` automates it. Every number along the way traced back to the same `AGG()` query you ran first in Snowflake.

### What's next

- Read the [known limitations](../known-limitations.md) table before pointing `pbipgen` at your own semantic view; most of what it can't do is there, with the reason and the workaround, rather than discovered as a surprise mid-generate.
- If your own semantic view has facts or dimensions on more than two tables, or a composite primary key, generate it and compare the diagnostics against what this guide's simpler two-table example produced.
- `examples/README.md` documents how to regenerate a committed example against a different
  Snowflake account and warehouse, and how its offline and live tests each verify it.
