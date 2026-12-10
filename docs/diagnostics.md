# Diagnostics

Every stage of the pipeline -- adapters, passes, translate, serialize -- reports through the one
vocabulary in `pbipgen/diagnostics.py`: a `Diagnostic` carries a `Code`, a `Severity`, the
fully-qualified `subject` it's about, a human `message`, and optionally `detail` (the offending
source text) and `remedy`. Tests assert on `Code` values, never on message text, so message
wording is free to improve without breaking the suite -- this catalogue documents that stable
contract, not the prose.

`Severity.ERROR` means an object was *not* emitted (a measure or column the generator refused to
produce); it never means "emitted, but maybe wrong." `WARNING` and `INFO` are both emitted --
`WARNING` when the result is a fallback the user should verify, `INFO` when it is routine and
expected.

A test asserts every member of `Code` has a row below and every row
below still exists as a member of `Code`, so this table cannot drift from the source enum -- the
same generation argument the code review makes for the quickstart's CLI reference and for
`docs/quickstart/assets/README.md`'s screenshot manifest.

## 001-039: translator refusals

A metric's SQL could not be translated to DAX, so its measure was not emitted.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN001` | `UNSUPPORTED_WINDOW_FUNCTION` | A window function other than the translatable ones (`SUM`/`AVG`/`MIN`/`MAX`/`COUNT` over a metric, `LAG`/`LEAD`, `RATIO_TO_REPORT`, `RANK`, `DENSE_RANK`, `ROW_NUMBER`, `PERCENT_RANK`, `CUME_DIST`, `FIRST_VALUE`, `LAST_VALUE`) -- e.g. `NTH_VALUE`, `NTILE` -- or a window nested inside an aggregate. |
| `PBIGEN002` | `UNSUPPORTED_FUNCTION` | A SQL function this translator does not emit a DAX equivalent for (wrong arity counts as this too): a UDF, a geospatial `ST_*` function, `LISTAGG`, or a scalar function outside the exact row-level set (`ABS`, `SIGN`, `SQRT`, `EXP`, `LN`, `POWER`, `ROUND`/`TRUNC` with a literal scale, `UPPER`, `LOWER`, `LENGTH`, `YEAR`, `QUARTER`, `MONTH`, `DAY`, `DATEDIFF` in a unit both engines count alike). `TRIM`, `SUBSTR`, `REPLACE` and `CONCAT` are refused because their text or NULL semantics differ from DAX's. |
| `PBIGEN003` | `UNSUPPORTED_EXPRESSION` | An expression shape with no DAX translation: `NULLIF` whose operands are not both row-level or both aggregates, `COUNT(DISTINCT ...)` of a computed value or with a `CASE ... ELSE` other than NULL, a multi-column `COUNT(DISTINCT ...)` over an expression, a `CASE` outside an aggregate, or a non-column argument to a per-row function. `COUNT(expr)`, `COALESCE`/`IFNULL`/`NVL` with any default, and multi-column distinct counts of columns are translated. |
| `PBIGEN004` | `UNSUPPORTED_SUBQUERY` | The expression is a subquery or full `SELECT`, not a scalar expression. |
| `PBIGEN005` | `UNSUPPORTED_QUALIFY` | `QUALIFY` filters on a window function result; DAX has no equivalent. |
| `PBIGEN006` | `UNSUPPORTED_LATERAL` | `LATERAL` / `FLATTEN` expands semi-structured data, which a DAX measure cannot do. |
| `PBIGEN007` | `PARSE_ERROR` | The metric's SQL could not be parsed as a Snowflake expression at all. |
| `PBIGEN008` | `MEASURE_REF_IN_ITERATOR` | A metric is referenced inside another metric's aggregate at the same grain; DAX's context transition would evaluate it per row, a different computation. Nested aggregation is translated: a metric homed on a table that the referenced metric's table relates to many-to-one becomes an X-iterator over the home table (`AVG(orders.total)` on REGION is `AVERAGEX('REGION', [TOTAL])`), under `SUM`/`AVG`/`MIN`/`MAX`, with only CASE, COALESCE or a comparison around the reference, and under `AVG`/`MIN`/`MAX` only when the inner metric is BLANK exactly where SQL gives NULL (a single `SUM`/`AVG`/`MIN`/`MAX`, not a `COUNT`). |
| `PBIGEN009` | `UNRESOLVED_REFERENCE` | A name in the SQL resolves to neither a column nor a metric in this view (also used, at `WARNING`, for OSSIE relationships/roles referencing an unknown dataset or column). |
| `PBIGEN010` | `METRIC_CYCLE` | Derived metrics reference each other in a cycle, so none of them can be ordered for translation. |
| `PBIGEN011` | `AMBIGUOUS_HOME_TABLE` | A metric with no `TABLE` property references columns from more than one table (or none), so its home table cannot be inferred. Set `measures.<name>.home_table` in the overlay to place it. |
| `PBIGEN012` | `UNSUPPORTED_NON_ADDITIVE_BY` | A metric's `NON ADDITIVE BY`. INFO: translated to the latest (ASC) or earliest (DESC) snapshot over the home table, Import-only. ERROR (measure not emitted): `ALIGNED BY`, a dimension that is not a column of the home table or of a table its active many-to-one relationships reach, a text, boolean or binary dimension (DAX compares text case-insensitively), or a DESCRIBE value the parser cannot read. |
| `PBIGEN013` | `UNSUPPORTED_ASOF_JOIN` | A relationship is an ASOF join (DESCRIBE shows it as a `{column, type: ASOF}` element in `REF_KEY`). A Power BI relationship is an equality on one column, so the adapter refuses it at extraction time, before a `Relationship` is constructed; the relationship is not emitted. |
| `PBIGEN014` | `UNSUPPORTED_RANGE_JOIN` | A relationship is a range join (`{start_column, end_column, type: RANGE}` in `REF_KEY`, with a `DISTINCT_RANGE` `CONSTRAINT` on the referenced table); refused the same way as `UNSUPPORTED_ASOF_JOIN`. |
| `PBIGEN015` | `DANGLING_DAX_REFERENCE` | An emitted measure or calculated column names a table, column or measure the final model does not contain -- almost always because a later pass (`PBIGEN045`, `PBIGEN048`, `PBIGEN061`) removed it after the translator had already resolved it; the object is dropped. |
| `PBIGEN016` | `UNSUPPORTED_PREDICATE_PATTERN` | A filter or `CASE` predicate outside the translatable grammar: a `LIKE`/`ILIKE` pattern other than `'abc'`, `'abc%'`, `'%abc'` or `'%abc%'` (a `_` wildcard, an inner `%`, or a `*`, `?` or `~` inside an `ILIKE` infix), a regular expression (`RLIKE`/`REGEXP_LIKE`), arithmetic on a column, an operand that is neither a column nor a literal, or a literal cast to anything but `DATE`/`TIMESTAMP`. The metric is not emitted. Text `=`, `<>`, `IN` and `LIKE` against a literal are emitted with `EXACT`/`CONTAINSSTRINGEXACT`, so they are case-sensitive as in Snowflake; `ILIKE` stays case-insensitive. At `WARNING`: a comparison with `NULL` (`c = NULL`) was emitted as the never-true test it is in SQL, so the filter keeps no rows. |
| `PBIGEN017` | `PREDICATE_ON_MEASURE` | A filter or `CASE` predicate tests a metric rather than a row-level column. A CALCULATE filter argument cannot evaluate a measure per row; expose the value as a fact first. A predicate on a finer-grain metric inside a nested aggregate (see `PBIGEN008`) is translated as a row-level `IF` over the home table. |
| `PBIGEN018` | `PREDICATE_SPANS_TABLES` | A predicate, a row-level `CASE` or an iterated expression reads a table other than the aggregate's home that no active many-to-one relationship from the home reaches (or reaches only across a limited Import/DirectQuery relationship). Where such a path exists the column is read with `RELATED` and an `OR` across tables becomes `FILTER` over the home table; without one, a DAX filter argument may read one table only and a row context cannot read another table, so there is no equivalent without guessing the join. |
| `PBIGEN019` | `WINDOW_PARTITION_NOT_EXCLUDING` | A window metric partitions with a plain `PARTITION BY`, or not at all (`OVER ()`). Only `PARTITION BY EXCLUDING` keeps the query's other filters, which is what DAX's filter context does; anything else would silently drop them. With `--allow-approximate`, `SUM(m) OVER ()` and `SUM(m) OVER (PARTITION BY p)` are emitted as `CALCULATE([m], ALLSELECTED())` / `ALLEXCEPT(...)` and reported as `PBIGEN026`, because the visual's other filters are kept. |
| `PBIGEN020` | `WINDOW_ORDER_UNSUPPORTED` | A window metric's `ORDER BY` is not translatable: a key that is neither an excluded dimension nor a metric; keys whose NULL placement differs (DAX takes one BLANK placement for every key -- give every key the same `NULLS FIRST` or `NULLS LAST`); an order that can have ties where the result would depend on how they are broken (`ROW_NUMBER`, `FIRST_VALUE`/`LAST_VALUE`, a `ROWS` frame or `LAG`/`LEAD` need every excluded dimension among the keys); no `ORDER BY` on a ranking function; or an `ORDER BY` on `RATIO_TO_REPORT`. |
| `PBIGEN021` | `WINDOW_FRAME_UNSUPPORTED` | A window frame outside the translatable set: a `RANGE` offset over anything but a single dimension key, a `RANGE` interval in a unit other than days, weeks, months or years, a `ROWS` offset that is not a positive integer literal, a frame on a ranking function, a `FIRST_VALUE`/`LAST_VALUE` frame that does not reach the first/last row, a `LAG`/`LEAD` default value, or a bounded frame with no `ORDER BY`. |
| `PBIGEN022` | `WINDOW_ARGUMENT_NOT_METRIC` | A window metric's argument is neither another metric nor `SUM`, `MIN` or `MAX` of an expression without a `ROWS` frame. Those three read the same over source rows as over the per-group results, so they are evaluated per group under `CALCULATE`. `AVG`, `COUNT`, `COUNT(*)`, `LAG`, `LEAD` and `RATIO_TO_REPORT` over source rows, and any `ROWS` frame (which counts result rows), would give a different number and are refused. |
| `PBIGEN023` | `WINDOW_REQUIRES_DIMS_IN_SCOPE` | `INFO`: a window metric was emitted with an `ISINSCOPE` guard, so it shows BLANK on any visual that omits one of its `PARTITION BY EXCLUDING` dimensions -- Snowflake rejects the equivalent query outright. |
| `PBIGEN024` | `PERCENTILE_UNSUPPORTED` | A percentile outside the translatable shapes `PERCENTILE_CONT(p)` and `PERCENTILE_DISC(p) WITHIN GROUP (ORDER BY x)`: a fraction that is not a numeric literal in [0, 1], more or fewer than one `ORDER BY` key, the two-argument form, or a `PERCENTILE_DISC` ordered by an expression rather than a column (its DAX iterates the column's distinct values). |
| `PBIGEN025` | `APPROXIMATE_AGGREGATE_REFUSED` | `APPROX_PERCENTILE`, `APPROX_COUNT_DISTINCT`, `HLL` or `MODE` (ties are broken arbitrarily in Snowflake; the opt-in breaks them by the largest value) without `--allow-approximate`. DAX has no sketch aggregates, so only the exact value can be emitted, and it differs from Snowflake's estimate by design. |
| `PBIGEN026` | `APPROXIMATE_AGGREGATE_EMITTED_EXACT` | `WARNING`: with `--allow-approximate`, an approximate aggregate was emitted as its exact DAX counterpart (`PERCENTILE.INC`, `DISTINCTCOUNTNOBLANK`); values can differ from Snowflake's estimate. |

## 040-059: model shape warnings

Something was still emitted, but the model's shape changed from what the semantic view declared.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN040` | `MISSING_PRIMARY_KEY` | A table (or a relationship's referenced table) declares no primary/unique key. |
| `PBIGEN041` | `COMPOSITE_KEY_SYNTHESISED` | A relationship needed a composite key, or referenced an undeclared join column; a hidden surrogate key column was synthesised. |
| `PBIGEN042` | `DISCONNECTED_TABLE` | A table has no relationship to any other table in the model. |
| `PBIGEN043` | `AMBIGUOUS_PATH_DEACTIVATED` | More than one filter path exists between two tables; all but one relationship on the extra paths were deactivated. Set `relationships.<name>.active: true` in the overlay to choose which one survives. |
| `PBIGEN044` | `ROLE_PLAYING_DIMENSION_DUPLICATED` | A dimension table is joined to a fact table more than once (role-playing), and the overlay's `role_playing.duplicate` names it: each further role is a copy of the dimension, `DIM (role)`, with its own active relationship. The copy has the same columns and base object, so results are exact, but no measures or hierarchies. Without the overlay key the further roles stay inactive relationships (`PBIGEN043`). |
| `PBIGEN045` | `DUPLICATE_COLUMN_DROPPED` | The semantic view declared the same column name twice (case-insensitively); the duplicate was dropped. |
| `PBIGEN046` | `NAME_COLLISION_RESOLVED` | A measure has the name of a column on its table (Power BI keeps one namespace per table); the measure was renamed to `<name> measure` (numbered if that is taken too), and every reference to it follows. |
| `PBIGEN047` | `SELF_RELATIONSHIP_DROPPED` | A relationship from a table to itself was dropped; Power BI does not support self-relationships. |
| `PBIGEN048` | `TABLE_WITHOUT_VISIBLE_COLUMNS` | Every column on a table ended up hidden, leaving nothing for a report author to see. |
| `PBIGEN049` | `UNDECLARED_COLUMN_PROJECTED` | A metric references a base-table column the semantic view never declared as a dimension or fact; it was projected as a hidden column with a guessed type. |
| `PBIGEN050` | `ROW_EXPRESSION_PUSHED_DOWN` | A row-level part of a metric was moved into a hidden native-SQL computed column on its home table, and the measure aggregates that column instead. This is exact: Snowflake evaluates the same per-row SQL, and the aggregation itself stays in DAX. It covers two cases: an operand DAX cannot express (a UDF, an `ST_*` or `REGEXP_*` function, `RLIKE`, or arithmetic inside a comparison, pushed as a value or a `BOOLEAN` column), and a DirectQuery metric's `*`-in-aggregate, rewritten to avoid a confirmed Fabric DirectQuery fold defect. The detail shows the SQL that now runs in Snowflake. The old name `DIRECTQUERY_MULTIPLICATION_PUSHED_DOWN` remains as an alias. |
| `PBIGEN051` | `PATH_ENUMERATION_TRUNCATED` | The number of filter paths between two tables exceeded the enumeration limit; only the first `MAX_PATHS_PER_PAIR` were considered. |
| `PBIGEN052` | `USING_RELATIONSHIP` | A metric's `USING (...)` names a relationship. **INFO**: it was inactive in the model, so the measure is wrapped in `CALCULATE(..., USERELATIONSHIP(...))`, the semantic view's own join. **WARNING**: it leads to a `role_playing.duplicate` copy, so the measure is unwrapped and gives the semantic view's result when filtered by the copy. **ERROR**: the name is not in the model, or the relationship was deactivated for an ambiguous multi-hop path that activating it would bring back; the measure is not emitted. |
| `PBIGEN053` | `NON_EQUI_JOIN_MATERIALISED` | **INFO**: with `generate --mode import --materialise-asof`, an ASOF or range relationship was rebuilt as an ordinary equality on a hidden `_PBI_MATCH_*` column of the fact table, computed in its native query (latest `eff <= value` for ASOF, `start <= value < end` for a range; no match gives no related row, as in Snowflake). The PBIGEN013/014 refusal is dropped. **WARNING**: the join could not be materialised (a computed key column, or no base table to select from); the refusal stands. |

## 060-079: input-format issues

Problems with the source document itself (OSSIE version/schema, or an unrecognised
`DESCRIBE SEMANTIC VIEW` row), not with any particular metric or relationship.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN060` | `UNKNOWN_OBJECT_KIND` | A `DESCRIBE SEMANTIC VIEW` row (or OSSIE object) has a kind this adapter does not recognise; it was skipped. |
| `PBIGEN061` | `PRIVATE_MEMBER_EXCLUDED` | A dimension/fact/metric marked private in the semantic view was excluded from the model surface. A private metric that a public metric depends on is still emitted, as a hidden measure, so the dependent's reference resolves. |
| `PBIGEN062` | `MEASURES_AUTOGENERATED` | A fact table had no measures after translation, so a default `SUM` measure per numeric fact column was generated for it. |
| `PBIGEN063` | `TABLE_FROM_DEFINITION` | A logical table's shape was taken from its `DEFINITION`/base-table columns rather than from its declared dimensions/facts. |
| `PBIGEN064` | `UNKNOWN_PROPERTY` | A `DESCRIBE SEMANTIC VIEW` or OSSIE property this adapter does not recognise was ignored (`INFO` from DESCRIBE, once per kind and property; a dimension's `CORTEX_SEARCH_SERVICE_*`, `IS_ENUM` and `SAMPLE_VALUES` properties are ignored without a note). |
| `PBIGEN065` | `UNSUPPORTED_OSSIE_VERSION` | The OSSIE document declares a schema version this reader does not support. A `0.2.x` version other than the supported one is a WARNING and is read anyway. |
| `PBIGEN066` | `UNSUPPORTED_EXPRESSION_DIALECT` | An OSSIE expression is written in a SQL dialect this reader does not accept. Accepted: `SNOWFLAKE`, `ANSI_SQL`, `DATABRICKS`, `BIGQUERY` and `DAX`. |
| `PBIGEN067` | `UNSUPPORTED_OPAQUE_DATATYPE` | An OSSIE `Opaque` datatype was refused by name rather than silently downgraded to string -- there is no portable Power BI representation for "a known type outside the portable vocabulary." |
| `PBIGEN068` | `MALFORMED_OSSIE_DOCUMENT` | The OSSIE YAML document could not be parsed into the expected shape: the root is not a mapping, `model_index` selects no `semantic_model`, or a relationship's `from_columns` and `to_columns` are empty or differ in length (that relationship is not emitted). |
| `PBIGEN069` | `KEY_LIST_FALLBACK_SPLIT` | A `DESCRIBE SEMANTIC VIEW` key-list property was recovered by a fallback string split rather than its normal structured form. |
| `PBIGEN070` | `MISSING_EXPRESSION` | An OSSIE `Field` or `Metric` has no `expression` at all, or an `expression` whose `dialects` list is empty; the object is omitted. Before this code the object was dropped with no diagnostic whatsoever. |
| `PBIGEN071` | `DUPLICATE_OBJECT_NAME` | Two OSSIE objects in the same scope have names differing only by case, which Power BI treats as one name; the later of the pair is dropped. |
| `PBIGEN072` | `EXTRA_SEMANTIC_MODEL_IGNORED` | The document declares more than one `semantic_model` and only the selected one was converted; a PBIP project holds exactly one model. |
| `PBIGEN073` | `DAX_EXPRESSION_PASSED_THROUGH` | An OSSIE metric supplied its expression in the `DAX` dialect, so it was emitted verbatim: no SQL-to-DAX translation ran and the function whitelist that gates every translated formula never applied to it. Emitted but unverified; a banned function (`COUNT`, `DISTINCTCOUNT`) or unbalanced brackets is an ERROR and drops the measure. |
| `PBIGEN074` | `CUSTOM_EXTENSIONS_DROPPED` | An OSSIE object carries `nonportable_extensions` (`custom_extensions` in 0.2) from a vendor this generator does not apply. These are not part of the Power BI model. The code is INFO, and the data is kept in the `.pbipgen/extensions.json` sidecar beside the project, structured and keyed by vendor, because Fabric's AMO server rejects TMDL annotations. A `POWER_BI` entry is applied instead (format string, display folder, hidden, sort-by column) and is not listed here. |
| `PBIGEN075` | `OSSIE_VERSION_DEPRECATED` | The document declares OSSIE `0.2.x`, which upstream replaced with `0.3.0.dev0`. It is converted to the 0.3 shape and read as usual; a WARNING. Re-export the model as `0.3.0.dev0`. |
| `PBIGEN076` | `INVALID_AGG_REFERENCE` | An `AGG(...)` call does not name a dataset-scoped metric (`AGG(dataset.metric)`): the target is unknown, a field, or a model-scoped metric. Also raised when the call carries a `FILTER` clause, appears in a field expression, or forms a reference cycle. The metric is not emitted. |
| `PBIGEN077` | `SOURCE_MEASURE_UNSUPPORTED` | A dataset-scoped metric evaluates `AGG(source.measure)`. The generated M source is a table or view query, so there is no measure relation to evaluate against, and the metric is not emitted. |
| `PBIGEN078` | `SOURCE_COLUMN_MATERIALISED` | `INFO`: a dataset-scoped metric references `source.<column>`, and no declared field exposes that column, so a hidden column was added to the table for the measure to aggregate. |
| `PBIGEN079` | `INVALID_KEY_DECLARATION` | A `primary_key` or `unique_keys` entry names a field the dataset does not declare, or names the same field twice ignoring case. The key is dropped, and relationship cardinality is then checked without it; a WARNING. |

## 080-099: storage-mode and DirectQuery legality

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN080` | `DIRECTQUERY_ILLEGAL_MEASURE` | A measure's DAX is not legal for a DirectQuery table (e.g. a disallowed function), so it was not emitted. |
| `PBIGEN081` | `STORAGE_MODE_DOWNGRADED` | Retired: never raised. A storage mode is never downgraded silently; an illegal measure or column is refused instead (`PBIGEN080`, `PBIGEN083`). Kept so the number is not reused. |
| `PBIGEN082` | `DIRECTQUERY_CALCULATED_RELATIONSHIP_COLUMN` | A relationship on a DirectQuery table involves a calculated column, which DirectQuery restricts. |
| `PBIGEN083` | `DIRECTQUERY_ILLEGAL_CALCULATED_COLUMN` | A calculated column's DAX is not legal for a DirectQuery table, so it was not emitted, and nor was any relationship on it. |
| `PBIGEN084` | `DIRECTQUERY_PASS_THROUGH_UNVERIFIED` | A pass-through DAX measure (`PBIGEN073`) sits on a DirectQuery or Dual table, where the DirectQuery-safe function list cannot be applied to it because it never went through the translator; it is emitted, and whether every function in it is DirectQuery-legal is unverified. INFO when every function in it is on the DirectQuery-safe list; otherwise a WARNING naming the unsafe ones. |
| `PBIGEN085` | `LIMITED_RELATIONSHIP` | An overlay's per-table storage put an Import table and a DirectQuery table on the two ends of a relationship, which Power BI makes a limited (cross-source-group) relationship. An `ERROR` that fails the run, unless the overlay sets `storage.allow_limited_relationships: true`, which makes it a `WARNING`. |
| `PBIGEN086` | `COMPOSITE_STORAGE_ASSIGNED` | `INFO`: `--mode composite` made each table on the one side of a relationship Dual and every other table DirectQuery; the detail lists both. |

## 090: navigation vs. native query

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN090` | `TABLE_KEPT_NATIVE_QUERY` | A table's M partition stayed a native query with an explicit `SELECT` list, instead of a plain navigation to the base table. |

## 100-109: serialization / environment

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN100` | `PATH_TOO_LONG` | A generated file path exceeds a filesystem path-length limit. |
| `PBIGEN101` | `UNKNOWN_DATA_TYPE` | A column's declared or inferred data type has no known Power BI mapping. An OSSIE field with an unknown `datatype` is omitted (`ERROR`); an OSSIE metric with one is emitted untyped, so it gets no type-derived format (`WARNING`). |

## 110-119: republish (`generate --merge-into`)

Ownership comes from `<project>/.pbipgen/manifest.json`; see `pbipgen/merge/merge.py`. Any
`ERROR` here aborts the merge before a single file is written.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN110` | `MERGE_OBJECT_REMOVED` | An object pbipgen generated last time is no longer generated (the metric, table or relationship left the semantic view), so the merge removed it. |
| `PBIGEN111` | `MERGE_ORPHAN_KEPT` | As `PBIGEN110`, but `--keep-orphans` kept the object; it stays pbipgen's and is removed by a later merge without the flag. |
| `PBIGEN112` | `MERGE_DANGLING_REFERENCE` | A hand-made object refers to a table, column or measure the merge would remove (or lives in a table the merge would remove); the merge aborts. |
| `PBIGEN113` | `MERGE_NAME_COLLISION` | A hand-made object has the name of an object pbipgen now generates (in the same table, or a measure name anywhere in the model); the merge aborts. |
| `PBIGEN114` | `MERGE_DRIFT` | A generated object was edited by hand since pbipgen wrote it. By default the edit is overwritten; with `--respect-edits` it is kept and the object is no longer pbipgen's. |
| `PBIGEN115` | `MERGE_NO_MANIFEST` | The project has no `.pbipgen/manifest.json`; ownership was decided from lineage tags, and hand edits to generated objects could not be detected this once. |
| `PBIGEN116` | `MERGE_CULTURE_KEPT` | The project already has a hand-authored `definition/cultures/<culture>.tmdl`. It is kept byte-for-byte and the generated Q&A synonyms are not written into it; delete the file (or move its terms into the source model) to let pbipgen own it. |

## 120-129: the `pbipgen.yml` overlay

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN120` | `CONFIG_INVALID` | The overlay file is not valid against its schema (an unknown key, a wrong type, an unsupported `version`); nothing is generated. |
| `PBIGEN121` | `CONFIG_UNKNOWN_REFERENCE` | The overlay names a table, column or measure the model does not have, or a pattern that matches nothing; nothing is generated until it is corrected. |
| `PBIGEN122` | `FORMAT_INFERRED` | Measure format strings were inferred, not declared: from the DAX shape (a share of a total is `0.0%`, a count `#,0`), the overlay's currency tokens, or the metric's declared type; the detail names each with its source. Override with the overlay's `formats` or a `[pbipgen:format=...]` COMMENT directive. |
| `PBIGEN123` | `DATE_HIERARCHY_GENERATED` | A `DATE` column has sibling columns whose SQL is `YEAR`, `QUARTER` or `MONTH` of it, so a Year > Quarter > Month > Date hierarchy was built from them; nothing is inferred from names. |
| `PBIGEN124` | `DATE_TABLE_MARKED` | The table's declared primary key is a single `DATE` column, so it is marked as a date table (`dataCategory: Time`); DAX time intelligence also needs those dates to be contiguous. |
| `PBIGEN125` | `HIERARCHY_NAME_COLLISION` | An overlay hierarchy has the name of a column or measure on its table; Power BI keeps one namespace per table, so nothing is generated until it is renamed. |

## 130-139: publishing to Fabric (`publish`)

The fix for each of `PBIGEN130`-`PBIGEN137`, from the CLI or PBIP Studio, is in
[troubleshooting](troubleshooting.md#pbigen130-to-pbigen137).

A failed step stops the publish; nothing after it runs. Secrets and tokens are redacted from
every message.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN130` | `PUBLISH_WORKSPACE_NOT_FOUND` | No single workspace with this name is visible to the identity; check the name and the identity's workspace role. |
| `PBIGEN131` | `PUBLISH_NO_CAPACITY` | The workspace is not on a Fabric, Premium or Premium Per User capacity, which the semantic-model item APIs need. |
| `PBIGEN132` | `PUBLISH_OPERATION_FAILED` | A request or long-running operation failed or timed out. As a WARNING: the model was published but its definition could not be read back, so `.pbipgen/published.json` was not updated. |
| `PBIGEN133` | `PUBLISH_DEFINITION_REJECTED` | The service refused the definition on create or update; the detail carries its message. |
| `PBIGEN134` | `PUBLISH_CONNECTION_NOT_FOUND` | No single Fabric Snowflake cloud connection matches the model's server and warehouse (or `--connection-id`); create or share one, or pass `--connection-id`. |
| `PBIGEN135` | `PUBLISH_BIND_FAILED` | Taking over the dataset or binding it to the connection failed. |
| `PBIGEN136` | `PUBLISH_AUTH_FAILED` | No token could be obtained, or the service refused the identity (HTTP 401 or 403). |
| `PBIGEN137` | `PUBLISH_REFRESH_FAILED` | The `--refresh` failed or did not finish in time; the detail carries the service's exception. |
| `PBIGEN138` | `PUBLISH_NO_RECORD` | The service model has no entry in `.pbipgen/published.json`, so service objects the project lacks are kept and service edits to generated objects cannot be detected this once; commit the record this publish writes. |

### Sync (`PBIGEN139`-`PBIGEN154`)

Raised by the scheduled sync between a semantic view and its Power BI models. Raised as review items or run diagnostics, never as exceptions.

| code | name | meaning |
| --- | --- | --- |
| `PBIGEN139` | `SYNC_CONFLICT` | Both sides changed the same field since the last sync and the field's owner is `REVIEW`; the item waits in the review queue. |
| `PBIGEN140` | `SYNC_UNTRANSLATABLE` | A Power BI expression change or new measure has no SQL equivalent yet; it waits in review with the DAX, or is marked Power BI only. |
| `PBIGEN141` | `SYNC_HELD_DESTRUCTIVE` | A delete or rename would break a Power BI report or Cortex agent that uses the object; it is held for approval even on automatic jobs. |
| `PBIGEN142` | `SYNC_RENAME_CANDIDATE` | One object disappeared and one with the same definition appeared in the same table; treated as a rename and held for approval. |
| `PBIGEN143` | `SYNC_BASE_MISSING` | The job has no base snapshot; run it in ADOPT mode first. Nothing is applied automatically. |
| `PBIGEN144` | `SYNC_STALE_WRITE` | One side changed between being read and being written; the write was aborted and is retried on the next run. |
| `PBIGEN145` | `SYNC_LOCK_BUSY` | Another run or approval holds the job's lock; this run stopped without changing anything. |
| `PBIGEN146` | `SYNC_VIEW_DROPPED` | The semantic view no longer exists; the job is marked `ORPHANED` and nothing is recreated. |
| `PBIGEN147` | `SYNC_MODEL_MISSING` | The Power BI semantic model or workspace no longer exists; the job is marked `ORPHANED`. |
| `PBIGEN148` | `SYNC_AUTH_FAILED` | The Fabric service principal secret was refused or has expired (HTTP 401 or 403); the job fails and admins are notified. |
| `PBIGEN149` | `SYNC_PAUSED` | The global kill switch or the job's own pause is set; the run was skipped. |
| `PBIGEN150` | `SYNC_DEFINITION_UNPARSEABLE` | The model's definition could not be read as TMDL (for example it was edited over XMLA into a shape this tool cannot round-trip); the job is `BLOCKED`. |
| `PBIGEN151` | `SYNC_YAML_VERIFY_FAILED` | The patched semantic view YAML failed `verify_only`; nothing was written and the change goes to review. |
| `PBIGEN152` | `SYNC_MULTIPLE_WRITERS` | More than one job is set as writer for the same view; only one pairing may write back to Snowflake. |
| `PBIGEN153` | `SYNC_ADAPTER_FELL_BACK` | An automated reverse-translation adapter (`cortex_complete`) failed, timed out or returned an invalid answer, so the item fell back to review-only. |
| `PBIGEN154` | `SYNC_EQUIVALENCE_MISMATCH` | A proposed SQL metric returned different numbers from the Power BI measure on the probe queries; approval needs an audited override. |
