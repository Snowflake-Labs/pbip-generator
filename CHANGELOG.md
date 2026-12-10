# Changelog

All notable changes to this project are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- The `pbipgen` agent skill for Claude Code and Cortex Code replaces `pbip-studio-deploy`. It
  covers installing, using and troubleshooting every path: the CLI, the stored procedures, PBIP
  Studio on App Runtime, the Python library, publishing to Fabric, and sync. Read-only checks run
  on their own; deploys, grants, merges and publishes wait for a yes. It comes with a symptom
  index and `skills/pbipgen/scripts/diagnose.py`, a read-only, standard-library check of the
  local install and the Snowflake objects each path needs. See `skills/README.md` to install it.
- Apache OSSIE `0.3.0.dev0` input, now the primary version. `0.2.x` is still read, converted to the
  0.3 shape, with a new deprecation WARNING (PBIGEN075); each version is validated against its own
  vendored schema, and the fixtures and `examples/tpch_semantic_model.yaml` are now 0.3.
  - The portable `sql` (`OSSIE_SQL_2026`) keeps its meaning: true division, ROUND ties away from
    zero, `TRUNC(x / y, 0)`. Constructs outside the language, free-form dialects and `ANSI_SQL` in
    a 0.3 document are refused (PBIGEN066); a quoted identifier that matches only in another case
    is unresolved.
  - Dataset-scoped metrics, `source.<column>` references (an unexposed column is added hidden,
    PBIGEN078), and `AGG(dataset.metric)` as a measure reference; same-named metrics in two
    datasets are renamed `<DATASET>_<METRIC>` (PBIGEN071). An `AGG` that names no dataset-scoped
    metric is PBIGEN076, `AGG(source.measure)` PBIGEN077.
  - `unique_keys` verify a relationship's one side; a key that names no field is dropped
    (PBIGEN079).
  - `nonportable_extensions` are kept in `.pbipgen/extensions.json` as objects, and a `POWER_BI`
    entry's `format_string`, `display_folder`, `is_hidden` and `sort_by_column` are applied.
  - `ai_context` synonyms become Q&A synonyms and its instructions fill a missing description.
- `pbipgen generate --ossie FILE` generates a project from an OSSIE model with no Snowflake
  connection; `validate` recognises a `.json` OSSIE document.
- Q&A synonyms are written as linguistic metadata in `definition/cultures/<culture>.tmdl`.
  **Behaviour change:** a Snowflake semantic view's `SYNONYMS` are now emitted too, so regenerated
  projects gain a culture part. A hand-authored culture file is kept by `--merge-into`
  (PBIGEN116).
- Bidirectional sync between a Snowflake semantic view and a Power BI semantic model
  (`pbipgen/sync`, `sql/sync.sql`, the app's **Sync** pages). Scheduled jobs run as
  `PBIPGEN_SYNC_OWNER`, a policy decides what applies automatically and what waits for review,
  and changes are audited. Includes impact lookup for reports and Cortex agents, email and
  webhook notifications, `MIGRATE_PUBLISH_RECORDS`, and an opt-in `cortex_complete` reverse
  translator (preview). See `docs/sync.md` and the sync section of `docs/known-limitations.md`.
- `generate --mode import --materialise-asof` (PBIGEN053): an ASOF or range relationship is
  rebuilt as an ordinary equality on a hidden `_PBI_MATCH_*` column computed in the fact table's
  native query, so the PBIGEN013/014 refusal no longer applies. Matching semantics were checked
  against Snowflake (latest `eff <= value`; `start <= value < end`; NULL when unmatched).
  DirectQuery keeps the refusal.
- A metric's `NON_ADDITIVE_DIMENSIONS` read from DESCRIBE now honours the `order` key
  (`DESCENDING` was previously read as ascending).
- Nested aggregation of a finer-grain metric (PBIGEN008, PBIGEN017): a metric homed on a table
  that the referenced metric's table relates to many-to-one, such as `AVG(orders.total)` on
  REGION, becomes `AVERAGEX('REGION', [TOTAL])`, which is the same computation. A predicate on
  such a metric becomes a row-level `IF`. Arithmetic around the reference, an equal grain, an
  inactive or limited relationship, and `AVG`/`MIN`/`MAX` over a COUNT-like metric (0 in SQL,
  BLANK in DAX) are still refused.
- `MODE(column)` is translated under `--allow-approximate` (PBIGEN025 without it, PBIGEN026 WARNING
  with it) as the most frequent value, ties broken by the largest.
- Overlay keys `types` (TABLE.COLUMN -> data type, PBIGEN049/101), `tables.<t>.primary_key`
  (PBIGEN040) and `relationships.<r>.cardinality: many` (many-to-many is never guessed); an
  unknown table or column is PBIGEN121.
- OSSIE `custom_extensions` (PBIGEN074) are kept in `.pbipgen/extensions.json` instead of being
  dropped (`nonportable_extensions` in 0.3).
- A pass-through DAX measure (PBIGEN073) that uses a banned function (`COUNT`, `DISTINCTCOUNT`) or
  has unbalanced brackets is now an ERROR and is dropped.
- Opt-in role-playing dimensions (PBIGEN044): the overlay key `role_playing.duplicate` (table names
  or globs) gives each further role of a dimension that one fact joins more than once its own copy,
  `DATES (SHIP_DATE_ID)`, with an active relationship, instead of an inactive relationship for
  USERELATIONSHIP (PBIGEN043, still the default). A pattern that matches no table is PBIGEN121.
- Metric `USING (relationship, ...)` (PBIGEN052): a metric that joins over an inactive relationship
  becomes `CALCULATE(<measure>, USERELATIONSHIP(...))`. A name that is not in the model, or a
  relationship deactivated for an ambiguous multi-hop path, refuses the measure. Read from DESCRIBE
  (`USING_RELATIONSHIPS`); OSSIE has no equivalent field.
- `--allow-approximate` also emits `SUM(m) OVER ()` and `SUM(m) OVER (PARTITION BY p)` (PBIGEN019) as
  `CALCULATE([m], ALLSELECTED())` / `ALLEXCEPT(...)`, reported as PBIGEN026. Without the flag they
  are still refused.
- OSSIE: BIGQUERY expressions are transpiled (PBIGEN066); a `0.2.x` document version other than the
  supported one is read with a WARNING (PBIGEN065).
- Pass-through DAX on DirectQuery tables (PBIGEN084) is INFO when every function is DirectQuery-safe,
  and a WARNING naming the others otherwise.
- Overlay keys `measures.<name>.home_table` (resolves PBIGEN011 placement) and
  `relationships.<name>.active` (choose the active path between two tables, PBIGEN043). Both are
  validated with PBIGEN120/121 and mirrored in `config.schema.json`.
- A metric's `NON ADDITIVE BY` is translated (`PBIGEN012`) to the latest (ASC) or earliest (DESC)
  snapshot over the metric's table, with Snowflake's NULL ordering, for number, date and time
  dimensions on the home table or a table it reaches many-to-one. Import-only. `ALIGNED BY` and
  other dimension types are refused.

- PBIP Studio visual redesign: a light Snowflake theme built on design tokens, self-hosted Lato and
  Source Code Pro fonts (OFL), a new homepage (hero, three-step guide, recent views and publishes), one
  end-to-end wizard (Model, Storage, Review, Deliver, then Publish) with a sticky Back/Next footer and the
  step kept in the URL, a collapsible view picker, a restyled history table, and more Snowflake, Power BI,
  Fabric and Entra brand assets. Nothing loads from an external host.
- PBIP Studio UI: a searchable Database > Schema > Semantic view tree, a per-table Import/DirectQuery/Dual
  storage grid (sent as the `storage.tables` overlay, with an allow-limited-relationships switch for
  PBIGEN085), and Snowflake/Power BI branding. The preview procedure now also returns `tables`
  (with columns and measures) and `relationships`, which drive a **Model** tab: a pan/zoom/drag diagram
  of tables and crow's-foot relationships where a table's storage mode can be set by clicking it.
- **PBIP Studio** (experimental), a Snowflake App Runtime app (`apps/snowsight-pbip/`): browse semantic views,
  preview diagnostics, download a PBIP, and publish to Fabric as a service principal or a signed-in
  user, with a republish diff, a workspace and connection picker, and publish history.
- Stored procedures `PREVIEW_PBIP_FROM_SEMANTIC_VIEW`, `PLAN_FABRIC_PUBLISH` and
  `REHASH_FABRIC_RECORD`, and the `PBIPGEN_PUBLISH_RECORDS` table.
- Playwright end-to-end tests for PBIP Studio (offline, in CI) and an opt-in live test of the app procedures.
- More SQL translates exactly to DAX instead of being refused:
  - row-level scalar functions `ABS`, `SIGN`, `SQRT`, `EXP`, `LN`, `POWER`, `ROUND`/`TRUNC` with a
    literal scale, `UPPER`, `LOWER`, `LENGTH`, `YEAR`, `QUARTER`, `MONTH`, `DAY` and `DATEDIFF`
    (not `WEEK`), each guarded so a NULL argument stays BLANK (`PBIGEN002`);
  - `COUNT(expr)` as `COUNTX`, `COALESCE`/`IFNULL`/`NVL` with any default, `NULLIF` outside a
    divisor, and multi-column `COUNT(DISTINCT a, b)` (`PBIGEN003`);
  - `LIKE '%x%'` and `'%x'` (case-sensitive, via `CONTAINSSTRINGEXACT` and `EXACT(RIGHT(...))`),
    `ILIKE` infix and suffix, and `TIMESTAMP` literals; `c = NULL` is emitted as the never-true
    test it is in SQL, with a `PBIGEN016` WARNING (`PBIGEN016`);
  - `PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY column)`, written out from its definition over
    `VALUES`, ties included (`PBIGEN024`);
  - a window metric over `SUM`, `MIN` or `MAX` of a column or expression, not only over
    another metric, when it has no `ROWS` frame (`PBIGEN022`).
  - the GA DAX window functions: `RANK`, `DENSE_RANK`, `ROW_NUMBER`, `PERCENT_RANK`, `CUME_DIST`,
    `FIRST_VALUE` and `LAST_VALUE` (`PBIGEN001`), several `ORDER BY` keys, metrics as keys, and
    explicit `NULLS FIRST`/`LAST` (`PBIGEN020`), and `FOLLOWING` bounds, descending `RANGE` frames
    and `ROWS` frames over several keys through `WINDOW` (`PBIGEN021`). Order-sensitive results are
    emitted only when the order has no ties; all are Import-only until the DirectQuery probe runs.
  - a row-level `CASE`, an iterated expression or an `OR` filter that reads a table on the one
    side of an active many-to-one relationship from the metric's table, through `RELATED`
    (`PBIGEN018`); an `OR` across tables becomes `FILTER` over the metric's table. A limited
    (Import to DirectQuery) relationship is not followed.

  All of the new DAX functions are Import-only until the DirectQuery folding probe passes.
- A row-level expression DAX cannot express -- a user-defined function, a geospatial or other
  untranslated scalar function, `RLIKE`/`REGEXP_LIKE`, or arithmetic in a predicate -- over the
  home table's own columns is now evaluated by Snowflake as a hidden column of the table's native
  query, and the measure aggregates that column, instead of the metric being refused
  (`PBIGEN050`, INFO). Works in Import and DirectQuery; tables with such a column keep their
  native query.
- Live integration tests for bidirectional sync (maintainer-only pytest suite, marker `sync_live`, plus
  `e2e-live/sync.live.spec.ts` for the `/api/sync` routes, the Sync pages and the health check). They
  run against a real Snowflake account and Fabric workspace in a run-scoped sandbox, with at least two
  checks per feature, and are excluded from the default test run.
- PBIP Studio deployment in one command: `apps/snowsight-pbip/scripts/setup.py all` prints every
  stage (bootstrap, procedures, network rule, integration, grants, secrets), each headed with the
  role it runs as, and applies them with `--apply` (one at a time with `--stage`). New `bootstrap`
  creates the owner, user and optional refresh roles and the database and schema; new `secrets`
  creates the Fabric secrets and a random `SESSION_KEY` from a local env file without printing a
  value. `.env.example` gains a "PBIP Studio deployment" block with every key they read.
- `diagnose.py --role`, and a real "secret mounting" check that fails when a secret is newer than
  the running service. `deploy.py deploy` runs it after deploying; `deploy` and `logs` take `--role`.

### Changed

- `PBIGEN050` is renamed `ROW_EXPRESSION_PUSHED_DOWN`, as it now covers every pushed row
  expression; `DIRECTQUERY_MULTIPLICATION_PUSHED_DOWN` remains as an alias.
- **Breaking (DAX output):** text equality, `<>`, `IN (...)` and literal-prefix or exact `LIKE`
  against a literal are now emitted with `EXACT` (e.g. `EXACT(LEFT('T'[C], 4), "Tech")`), so they
  are case-sensitive like Snowflake's default collation instead of matching `west` for `'West'`.
  `ILIKE` is unchanged. `EXACT` is treated as DirectQuery-safe but has not yet been probed for
  folding. Text ordering comparisons and column-to-column text equality are still
  case-insensitive (`PBIGEN016`, docs/known-limitations.md).
- A measure with the name of a column on its table is now renamed to `<name> measure`, and
  references follow, instead of being dropped (`PBIGEN046`).
- A DirectQuery-illegal calculated column is now removed from the model, with its relationships
  (`PBIGEN083`); before, the ERROR was raised but the column was still emitted.
- ASOF and range relationships are now detected in `DESCRIBE SEMANTIC VIEW` output (and range
  joins' `CONSTRAINT` rows recognised) and in OSSIE, and refused with `PBIGEN013` / `PBIGEN014`
  ERRORs, so the run exits 1; before, they were mis-read as equality joins.
- OSSIE: a `model_index` that selects no model, and a relationship whose `from_columns` and
  `to_columns` are empty or differ in length, are now `PBIGEN068` (before, 060 or silently
  zipped). A metric with an unknown `datatype` is emitted untyped with a `PBIGEN101` WARNING
  instead of silently becoming text.
- An unrecognised `DESCRIBE SEMANTIC VIEW` property now raises `PBIGEN064` (INFO, once per kind
  and property) instead of being ignored silently.

### Fixed

- `tools/deploy_sproc.py` runs through `snow sql` instead of Snowpark, so it works with any `snow`
  connection (key-pair `private_key_path` included), needs no Python packages, and takes `--role`.
- PBIP Studio grants: the model role now gets `USAGE` on the install database and schema, without
  which the procedure grants were unusable.
- `.gitignore` covers every `.env.*` file except the tracked `*.example` ones.
- Sync: the job's `IS_WRITER` setting now drives the merge policy, so a read-only job no longer
  behaves as a writer (or the reverse).
- Sync: a metric dropped on the view side is now held as a deletion; before, it was misread as a
  Power BI-only addition and never held.
- Sync: agent dependencies are now found with `DESCRIBE AGENT`; `SHOW AGENTS` does not return the
  spec, so agents were never detected as dependents. A failed dependency scan now reports its
  error text in `unknown`.
- Sync: the review queue's `TAKE` column is now filled in, and a proposed translation is stored
  as NULL when there is none; before, it was stored as the text `None` and written into the model.
- Sync: changes you have approved are now applied by the next run even when `auto_apply_pbi` is off.
- Sync: the dependency scan no longer fails the run when one report cannot be read; that report is
  skipped, a note is recorded, and the scan only runs when a field is removed or renamed.
- Sync: `APPLY_SV_REVIEW` refuses more than 100 items in the procedure itself, not only in the web route.
- Sync: `refresh_after_write` is now honoured; a failed refresh is audited as `REFRESH_FAILED` and does not fail the run.
- Sync: saving a second writer for a view now fails with `PBIGEN152` in the message, and the web API returns 409 `SYNC_MULTIPLE_WRITERS`.
- Sync: re-saving a job clears an expired lock and its failure count; a live lock is kept.
- Sync: `SUM(x) * 2` and `2 * SUM(x)` no longer count as a change after a round trip.
- Sync: approving a conflict needs an explicit `take` (`sv` or `pbi`); the web job page offers "Keep Snowflake" and "Keep Power BI".
- Sync: an approved review row is marked `APPLIED` once written, so it is not applied twice.
- Sync: translations proposed by `cortex_complete` are checked against Power BI on live data; a mismatch is reported as `PBIGEN154`, and a check that cannot run is reported as not checked.
- Web: the local dev connection issues `USE SECONDARY ROLES NONE`, so it no longer carries admin through secondary roles; set `PBIPGEN_DEV_SECONDARY_ROLES=ALL` to opt out.

### Removed

- `PBIGEN081` (`STORAGE_MODE_DOWNGRADED`) is retired: it was never raised. The number is not reused.

## [2.0.0] - 2026-11-20

First public release under the Apache-2.0 license. Earlier development history is not part of
this repository; this entry summarises what the release contains.

### Security

- `pbipgen publish` no longer follows a long-running-operation `Location` outside the Fabric and
  Power BI APIs, so the bearer token cannot be sent to a foreign host.
- A failed `az` invocation reports only the exception type and exit status, never its stderr
  (which can carry tenant or subscription identifiers).
- `tools/deploy_sproc.py` validates the database, schema, repository, ref and version values it
  substitutes into `sql/install.sql`.
- Quoted semantic-view names that contain dots now resolve to the correct database.

### Added

- **Two input formats, one pipeline.** A Snowflake adapter that lowers `DESCRIBE SEMANTIC VIEW`
  output onto a frozen intermediate representation, and an Apache OSSIE adapter that lowers an
  OSSIE YAML model onto the same IR, validated against the vendored OSSIE schema. Unrecognised
  object kinds and properties produce an INFO diagnostic and are skipped, never an exception.
- **A complete PBIP project as output.** `<name>.pbip`, a TMDL `<name>.SemanticModel/`, and a
  minimal PBIR `<name>.Report/` with one blank page, written with the per-file encoding Power BI
  Desktop and Fabric expect.
- **Storage modes.** Import, DirectQuery and Dual, with legality gates (`PBIGEN080`-`PBIGEN084`)
  that refuse DirectQuery-illegal DAX and calculated columns by name rather than emitting a model
  that fails at query time.
- **Direct table navigation.** Tables whose columns are bare passthroughs or supported date-part
  calculations query their base table through `Snowflake.Databases` navigation, so Power BI shows
  no native-query permission prompt. Tables that need arbitrary SQL keep a fold-enabled
  `Value.NativeQuery` partition.
- **Relationships from the source model.** Declared relationships become Power BI
  relationships with resolved cardinality; renamed join columns resolve to the declared column,
  and composite or undeclared keys are synthesised into a single-column surrogate. Role-playing
  and ambiguous paths are reported with a named diagnostic.
- **A bounded SQL → DAX translator.** A closed whitelist of expression shapes, covering
  aggregates, arithmetic, `CASE`/`IFF`, `COALESCE`, `NULLIF`, date parts and cross-table derived
  metrics. Anything outside the whitelist is refused with a `PBIGEN###` code, never guessed.
  Import mode renders aggregates over row expressions with `X` iterators; DirectQuery pushes
  multiplication inside an aggregate down into Snowflake as a hidden projected column.
- **Hidden-input projection.** Columns a metric references but the source never declared are
  projected and hidden, so the metric still translates.
- **OSSIE `DAX`-dialect metrics** pass through verbatim (`PBIGEN073`), checked for dangling
  references (`PBIGEN015`) against the final model.
- **Deterministic output.** Every lineage tag and timestamp derives from a single
  `GenerationContext`, so the same input produces byte-identical output across runs, processes
  and platforms, and a change to one table leaves every other table's lineage tags untouched.
- **Three entry points.** A Python library, the `pbipgen describe | generate | validate` CLI,
  and Snowflake stored procedures installed by `sql/install.sql` (from a Git repository
  tag, PyPI, or a checkout through `tools/deploy_sproc.py`) in four kinds
  (`tmdl`, `pbip`, `tmdl-zip-url`, `pbip-zip-url`), the zip kinds returning a presigned download
  URL.
- **`pbipgen publish`.** Publishes a project's semantic model to a Fabric workspace over the
  Fabric REST API (standard library only, no extra dependency), merging into the service's
  definition so objects added there survive, then binds it to a Snowflake connection and
  optionally refreshes it. Service-principal or Azure CLI auth; secrets are redacted from all
  output. Errors are `PBIGEN130`-`PBIGEN138`.
- **A wider translator, still closed.** `MEDIAN`, `STDDEV`/`STDDEV_POP`, `VARIANCE`/`VAR_POP`
  (guarded so a single row gives BLANK, as Snowflake gives NULL), `COUNT_IF`, and
  `PERCENTILE_CONT(p) WITHIN GROUP (ORDER BY x)`. Filter predicates accept `OR`, `NOT`, `IN`,
  `BETWEEN`, `IS [NOT] NULL`, column-to-column comparisons and prefix `LIKE`; multi-branch `CASE`
  becomes `SWITCH(TRUE(), ...)`. Window metrics over `PARTITION BY EXCLUDING` -- cumulative,
  trailing `RANGE` intervals, `RATIO_TO_REPORT` -- translate without a marked date table.
  Approximate aggregates are refused unless `--allow-approximate`. Each nearest unsupported
  neighbour is refused under its own code (`PBIGEN016`-`PBIGEN026`). New functions are
  Import-only (`PBIGEN080`) until a live DirectQuery probe records that they fold.
- **Transpiled OSSIE dialects.** Metrics in the `DATABRICKS` dialect are transpiled first, so a
  metric view's `agg(x) FILTER (WHERE p)` becomes `CALCULATE(..., KEEPFILTERS(p))` and
  `TRY_DIVIDE(a, b)` becomes `DIVIDE(a, b)`.
- **Ownership-aware regeneration.** `generate --merge-into` regenerates only the objects pbipgen
  owns, keeps everything added by hand or in the service, refuses a merge that would break a
  user measure (`PBIGEN110`-`PBIGEN114`), and is idempotent. `pbipgen diff` lists what changed
  between two projects.
- **A `pbipgen.yml` overlay** (`--config`): display folders, hierarchies, format strings,
  currency and per-table storage, validated against a JSON Schema (`PBIGEN120`-`PBIGEN125`).
  Format strings are inferred from the measure's shape and type, each choice reported.
- **Composite storage** (`--mode composite`): facts in DirectQuery, dimensions in Dual.
- **CI integration.** `--diagnostics-format json|sarif` and `--fail-on`, a composite GitHub
  Action (`action.yml`), and GitHub Actions, Azure DevOps and dbt examples under `examples/ci/`.
- **A stable diagnostics catalogue.** Every warning and refusal carries a banded `PBIGEN###`
  code, documented in [`docs/diagnostics.md`](docs/diagnostics.md) and kept in sync by a test.
- **Test tiers.** Offline unit, golden, schema and Tabular Editor tiers run in public CI; a
  credential-free engine tier evaluates the generated DAX over inline data; maintainer-only live
  tiers reconcile every measure against Snowflake's `SEMANTIC_VIEW()` aggregates in a deployed
  Fabric model.
- **A larger corpus.** 28 `DESCRIBE` fixtures (14 synthetic shapes: role-playing dates, snowflake
  chains, conformed multi-fact, 200+ metrics, quoted and Unicode identifiers, long names, window,
  statistical, `CASE`-heavy and private-member views), each with reconstructed DDL and pinned
  diagnostic counts, plus three OSSIE fixtures with pinned outcomes. A pure-Python value oracle
  checks translated DAX against the equivalent SQL over inline rows, and property tests fuzz the
  translator.

### Fixed

Found by the corpus, oracle and fuzzing before release:

- `DIV0`/`DIV0NULL` translated with the wrong zero-denominator result.
- `DIV0`/`DIV0NULL` DAX was rejected by the engine (a non-constant `DIVIDE` alternate, error 3241803927); the alternate is now the constant `0`, with an `IF(ISBLANK(..), BLANK(), ..)` guard for a blank operand that DirectQuery legality accepts.
- Direct-navigation partitions did not quote non-plain source column names.
- `lint_dax` could crash on some malformed input instead of reporting it.
- A private metric that a public one depends on is emitted hidden rather than dropped.
- Identifiers containing `OVER(`-like text inside quotes were refused by the pre-parse check.
- Projected hidden inputs lost the quoting of quoted identifiers.
- `TRY_DIVIDE` was transpiled to an `IFF` the translator refused.
- A DirectQuery-illegal measure (`PBIGEN080`) was reported but still emitted; it is now dropped,
  and the reference check drops every measure that depends on it, however indirectly.

