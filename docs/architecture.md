# Architecture

`pbipgen` turns a Snowflake Semantic View (or an Apache OSSIE YAML document) into a Power BI
Project: `<name>.pbip`, `<name>.SemanticModel/` (TMDL), and `<name>.Report/` (PBIR). It can also
merge into an existing project, publish to Fabric, and keep a view and a published model in sync
in both directions.

This doc is a map, not a tutorial -- for "how do I generate a project," see the
[quickstart](quickstart/pbip-from-snowflake-semantic-view.md) or [usage](usage.md). The authoritative detail always lives in the module it
describes; this doc points at those docstrings rather than duplicating them, so it can't drift
as badly as a hand-maintained architecture doc usually does.

## The pipeline: adapters -> passes -> serialize

Three layers, over one frozen-dataclass IR (`pbipgen/ir/`):

```mermaid
flowchart TD
    sv[("Snowflake semantic view<br/>DESCRIBE SEMANTIC VIEW")] --> snow["adapters/snowflake/"]
    ossie[/"OSSIE YAML"/] --> oss["adapters/ossie/"]
    snow --> ext["Extraction<br/>Model + list[ExtractedMetric]<br/><i>extraction.py</i>"]
    oss --> ext
    overlay[/"pbipgen.yml overlay<br/><i>config.py</i>"/] -.-> build
    ext --> build["passes/build.py::build"]
    build <--> translate["translate/<br/>dax, column_dax, typemap"]
    build --> model["Model<br/>refined, measure-complete"]
    model --> ser["serialize/pbip.py::create_pbip<br/>tmdl, pbir, mquery"]
    ser --> files[/"{path: file text}<br/>.pbip, .SemanticModel/, .Report/"/]
    files -.->|"generate --merge-into"| merge["merge/<br/>manifest-based ownership"]
    merge -.-> publish["publish/fabric.py"]
    files -.-> publish
    publish -.-> fabric[("Fabric workspace")]

    diag["diagnostics.py -> report.py<br/>text / JSON / SARIF"]
    build -. Diagnostic .-> diag
    snow -. Diagnostic .-> diag
    ser -. Diagnostic .-> diag
```

* **`ir/`** -- the intermediate representation every stage agrees on. `Model`, `Table`,
  `Column`, `Measure`, `Relationship`, `Role`, `Diagnostic`. Nothing here knows about Power BI
  file formats or SQL parsing; that separation is what lets a second input format (OSSIE) reuse
  the whole downstream pipeline. Everything is frozen -- a stage that wants to change the model
  returns a new one, because pass ordering is load-bearing (see below) and in-place mutation
  would make that invisible. See the module docstring in `pbipgen/ir/__init__.py`.
* **`extraction.py`** -- the adapter -> pass boundary: `Extraction` bundles a `Model` with the
  raw `ExtractedMetric`s the passes still have to translate to DAX. Generic across every source
  format; no adapter is imported here just to reuse these two dataclasses.
* **`adapters/`** -- one package per input format. `adapters/snowflake/` runs
  `DESCRIBE SEMANTIC VIEW` (live session, via `snowflake-snowpark-python`, which comes with the
  `snowflake` and `dev` extras and is never a runtime dependency of the package itself) or reads
  a fixture. `adapters/snowflake/describe.py` is deliberately tolerant of object kinds and
  properties it doesn't recognize: an unfamiliar row produces an INFO diagnostic and is skipped,
  never an exception. `adapters/ossie/reader.py` reads an
  [Apache OSSIE](https://github.com/apache/ossie) YAML document offline, no session required, onto
  the *exact same* IR shape, so every downstream stage runs unchanged for either input format.
  `versions.py` detects the version and converts a 0.2 document to the 0.3 shape, so one lowering
  path serves both; `expressions.py` picks a dialect and rewrites `AGG(...)`, and `vendor.py`
  reads `nonportable_extensions` and `ai_context`. Each version is validated against its own
  vendored schema in `adapters/ossie/schema/`.
* **`config.py`** -- reads the optional `pbipgen.yml` overlay (schema in `config.schema.json`)
  and supplies the overlay passes `build` runs: model hints, per-table storage, relationship
  activity, measure home tables, and the final reference check.
* **`passes/`** -- rewrites and enriches the `Model` in one fixed order. `passes/build.py::build`
  is the single place that order is encoded; see "Pass ordering" below.
* **`translate/`** -- SQL-to-DAX expression building (`translate/dax.py` for measures,
  `translate/column_dax.py` for calculated columns, `translate/typemap.py` for data types), used
  by `passes/` rather than called directly by adapters or serializers. `translate/dax.py` is a
  closed whitelist of expression shapes, each with a named failure mode when it can't be met.
  Import mode renders `SUM(expr)` over a non-column expression as `SUMX(table, expr)`, since DAX's
  `SUM` only accepts a bare column reference; in DirectQuery, the pushdown pass instead pushes
  multiplication inside DirectQuery aggregates into Snowflake, and the translator emits a plain
  aggregate over the hidden projected column.
* **`serialize/`** -- `serialize/pbip.py::create_pbip` walks the finished `Model` into the actual
  `.pbip`/TMDL/PBIR file tree (`serialize/tmdl.py` for the semantic model, `serialize/pbir.py` for
  the report, `serialize/mquery.py` for the M partition/navigation expressions each table gets,
  `serialize/culture.py` for the Q&A synonyms' `cultures/<culture>.tmdl` linguistic metadata).
  `pbip.py` also owns the **per-file** encoding rule (not uniform; pinned
  in the test suite's canonical captures), verified against a real `te init --serialization pbip` capture
  and a real Power BI Desktop open.
* **`genctx.py`** -- the only place IDs and timestamps are minted, so the same input produces
  byte-identical output on every run, and adding a measure to one table leaves every other
  table's lineage tags untouched.
* **`merge/`** -- ownership-aware regeneration. A sidecar `.pbipgen/manifest.json` hashes every
  object pbipgen wrote, so objects a person added survive `generate --merge-into`;
  `merge/diff.py` backs `pbipgen diff`, and `merge/tmdl_reader.py` reads existing TMDL back in.
* **`publish/`** -- `publish/fabric.py`'s `FabricClient` finds the workspace, merges over the
  current definition, calls `updateDefinition`, binds the datasource to the Fabric cloud
  connection, and optionally refreshes. Shared by `pbipgen publish` and the sync gateway.
* **`sync/`** -- the bidirectional sync engine; see "Sync" below and [`docs/sync.md`](sync.md).

## Front doors

Every front door calls the same `adapters -> passes -> serialize` pipeline over the same
functions, and the CLI and sproc output has been verified byte-identical over the same input
against a live account -- see `pbipgen/sproc/handler.py`'s module docstring.

```mermaid
flowchart LR
    subgraph doors["Front doors"]
        cli["cli.py<br/>describe | generate | validate | diff | publish"]
        action["action.yml<br/>GitHub Action"]
        studio["apps/snowsight-pbip/<br/>PBIP Studio"]
        gen_sp["sproc/handler.py<br/>via sql/install.sql"]
        sync_sp["sproc/sync_handler.py<br/>via sql/sync.sql"]
    end

    action --> cli
    studio -->|"EXPORT_* / PREVIEW_* / PLAN_FABRIC_PUBLISH"| gen_sp
    studio -->|"SAVE_ / PLAN_ / RUN_SYNC_JOB, APPLY_SV_REVIEW, ..."| sync_sp
    task(["TASK per sync job"]) -->|"RUN_SYNC_JOB"| sync_sp

    cli --> pipeline["adapters -> passes -> serialize"]
    gen_sp --> pipeline
    cli --> mp["merge/ + publish/fabric.py"]
    gen_sp --> mp
    sync_sp -->|"build_model_and_target"| pipeline
    sync_sp --> runtime["sync/runtime.py"]
```

* **`pbipgen/cli.py`** -- the `pbipgen describe|generate|validate|diff|publish` command-line front
  end, run locally or from CI. Imports `snowflake.snowpark` lazily, so `--help` and every path
  that never touches Snowflake works without the package installed. `action.yml` wraps
  `generate --merge-into`, `diff` and `publish` as a GitHub Action.
* **`pbipgen/sproc/handler.py`** -- the export, preview and Fabric-publish-planning procedures
  (`sql/install.sql` lists them, or deploy with `tools/deploy_sproc.py` from a checkout). Each
  runs `DESCRIBE SEMANTIC VIEW` itself over the caller's live session -- the one place in the
  generation path that executes SQL outside `adapters/`.
* **`pbipgen/sproc/sync_handler.py`** -- the sync procedures installed by `sql/sync.sql`
  (`RUN_SYNC_JOB`, `PLAN_SYNC_JOB`, `SAVE_SYNC_JOB`, `APPLY_SV_REVIEW`, ...), plus the
  `PBIPGEN_SYNC_*` state tables and roles. `SAVE_SYNC_JOB` creates one TASK per job.
* **`apps/snowsight-pbip/`** -- PBIP Studio, a Next.js app for Snowflake App Runtime that calls
  the procedures above. Its TypeScript Fabric client must send the same requests as
  `publish/fabric.py`.

## Sync

A scheduled three-way sync between one semantic view and the Power BI model published from it.
Everything in `sync/` is pure except `runtime.py`, which does I/O only through an injected
`Gateway`; `gateway.py::SnowflakeGateway` implements it over a Snowpark session and
`publish.fabric.FabricClient`.

```mermaid
flowchart TD
    sv[("Semantic view")] -->|"load_view: YAML -> generator pipeline"| from_sv["from_sv.py"]
    pbi[("Power BI model<br/>Fabric getDefinition")] -->|"TMDL parts"| from_tmdl["from_tmdl.py"]
    base[("BASE snapshot<br/>PBIPGEN_SYNC_SNAPSHOTS")] --> engine

    from_sv -->|"field IR (fields.py)"| engine
    from_tmdl -->|"field IR"| engine
    engine["engine.py::plan_sync<br/>merge3, policy, identity, impact"]

    engine -->|"SV -> PBI changes"| apply_pbi["apply_pbi.py + tmdl_props.py"]
    apply_pbi -->|"updateDefinition + refresh"| pbi

    engine -->|"PBI -> SV changes"| reverse["reverse/<br/>review_only | cortex_complete"]
    reverse --> equiv["equivalence.py<br/>DAX vs SEMANTIC_VIEW() probes"]
    equiv --> review[("PBIPGEN_SYNC_REVIEW")]
    review -.->|"APPLY_SV_REVIEW approvals,<br/>applied on the next run"| engine
    engine -->|"writer jobs only"| apply_sv["apply_sv.py<br/>patched YAML"]
    apply_sv -->|"SYSTEM$CREATE_SEMANTIC_VIEW_FROM_YAML<br/>verify_only, then write"| sv

    runtime["runtime.py::run_sync_job<br/>RUN | DRY_RUN | ADOPT"] -.-> engine
    runtime -.->|"new BASE, audit row"| base
```

`runtime.py`'s `_run` is the authoritative run sequence (lock, load both sides, plan, probe,
queue reviews, write Power BI, write the view if the job is a writer, re-read, save BASE, audit,
unlock); `docs/sync.md` covers roles, policy, notifications and the kill switch.

## Pass ordering

`passes/build.py::build` runs, in this order (steps marked *overlay* run only when a
`pbipgen.yml` overlay is supplied):

1. `config.apply_model_hints` (*overlay*), then `materialise_non_equi.materialise_non_equi_joins`
   when requested in Import mode and the view has non-equi joins.
2. `relationships.refine_relationships` -- composite-key synthesis, cardinality inference,
   role-playing detection, ambiguous-path resolution, disconnected/columnless reporting.
3. `projection.project_undeclared_references` -- projects base-table columns a metric references
   but the semantic view never declared as a dimension or fact.
4. `storage.assign_storage_mode` -- decides Import vs. DirectQuery per table; then
   `config.apply_storage` and `storage.check_limited_relationships` (*overlay*).
5. `config.apply_relationship_activity` and `config.apply_home_tables` (*overlay*).
6. `directquery_pushdown.push_directquery_multiplications` -- rewrites a DirectQuery metric's
   `*`-in-aggregate into a native-SQL computed column, dodging a confirmed Fabric fold defect.
7. `measures.build_measures` -- translates each metric's SQL to a DAX measure.
8. `navigation.classify_navigation` -- decides which tables get a plain navigation partition vs.
   keep their native query.
9. `facts.generate_fact_measures` -- autogenerates a default measure for any fact table that
   still has none.
10. `storage.enforce_directquery_dax_legality`, `storage.enforce_calculated_column_dax_legality`,
    `storage.flag_calculated_relationship_columns` -- the storage-mode legality gates.
11. `metadata.apply_metadata` (folders, hierarchies, date tables) and `formats.apply_formats`.
12. `references.verify_emitted_references`, then `typecheck.report_unknown_data_types`, then
    `config.check_references` (*overlay*).

Each step in that order exists because running it out of order caused a real bug; `build`'s own
docstring is the authoritative explanation for each one (relationships/projection must precede
measures because the translator resolves column references against the table's final column
list; storage-mode assignment and the pushdown pass must precede measures because the pushdown
pass rewrites metric SQL before it is translated; navigation classification runs after measures
because `build_measures` can push untranslatable row expressions down into computed columns that
keep their table on a native query; the legality gates inspect final DAX and relationship shape,
so they must run after everything that produces either; metadata and formats read final DAX; and
reference verification must see the final, post-gate column and measure lists). Read `build()`'s
docstring in `pbipgen/passes/build.py` before reordering anything in that list.

## Diagnostics

Every stage reports through `pbipgen/diagnostics.py`'s `Code`/`Severity`/`Diagnostic`, never
through ad hoc exceptions or print statements; `pbipgen/report.py` renders them as text, JSON or
SARIF. See [`docs/diagnostics.md`](diagnostics.md) for the full catalogue.
