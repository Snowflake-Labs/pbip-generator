# Vendored Ossie schemas

Both files come from `github.com/apache/ossie`, path `core-spec/ossie-schema.json`. Each is renamed
here with its `version` constant, because the reader validates property sets per version and
upstream keeps only the newest schema at that path.

| File | Upstream commit | Captured |
|---|---|---|
| `ossie-schema-0.3.0.dev0.json` | `4366ddaeb96f95908c19254aef1eaa9a73ebdc46` | 2026-11-30 |
| `ossie-schema-0.2.0.dev0.json` | `faa02810f7f07a3cb084ef383ec3bea48cc39ca9` | 2026-09-12 |

The 0.2 file was earlier pinned to `88e0011148283302c9a04cd0287e00e0b9d87354` (2026-08-19), under
upstream's older filename `core-spec/osi-schema.json`. That refresh added `SIGMA`, `THOUGHTSPOT` and
`DAX` to `Dialect`, `POWER_BI` to `Vendor.examples`, and the document-level `dialects`/`vendors`
manifests, while leaving `DataType` unchanged.

## 0.2.0.dev0 → 0.3.0.dev0

| Change | How the reader handles it |
|---|---|
| The `semantic_model` array wrapper is gone; the document root is the model | `versions.normalize_v02` unwraps a 0.2 document into the 0.3 shape, so one lowering path serves both. `model_index` is 0.2-only. |
| `custom_extensions` is renamed `nonportable_extensions`; `data` is an object, not a JSON string | 0.2 `data` strings are parsed during normalization (`PBIGEN068` when they are not JSON). `POWER_BI` entries are applied; every entry is kept in the sidecar. |
| Root-level `dialects`/`vendors` manifests removed | No effect: the reader never consulted them. |
| `Dialect` is a free-form string, not an enum; `OSSIE_SQL_2026` is the portable language | Accepted dialects are listed in `adapters/ossie/expressions.py`; any other string is refused by name with `PBIGEN066`. `ANSI_SQL` is accepted only in 0.2 documents. |
| `Expression` gains a top-level `sql` (OSSIE_SQL_2026), authoritative over an `OSSIE_SQL_2026` `dialects` entry | `expressions.resolve_expression` dialect order. |
| `Dataset` gains `metrics` (dataset-scoped) | Lowered with an explicit home table. Same-named metrics in two datasets are disambiguated (`PBIGEN071`). |
| `AGG(dataset.metric)` and `AGG(source.measure)` | The first becomes a DAX measure reference; the second is refused (`PBIGEN077`). |
| Keys and metric expressions refer to *fields*, not source columns | Keys are validated against fields (`PBIGEN079`); `source.column` in a dataset-scoped metric reuses a field or materialises a hidden column (`PBIGEN078`). |
| `ai_context` is a string or `{instructions, synonyms, examples}` | Synonyms go to the culture's linguistic metadata; instructions fill a missing description. |
| `DataType` unchanged | `translate/typemap.py`'s tables still match; a typemap test checks both files' enums. |

## Why vendored, and how freshness is checked

Vendored rather than fetched at runtime: a stored procedure has no network access to GitHub, and
this generator must never guess at Ossie's `DataType` enum from memory (see
`pbipgen/translate/typemap.py`'s `OSSIE_TO_PBI_TYPE` and `OSSIE_OPAQUE_DATATYPES`).

The typemap test reads the `DataType` enum from both files, so an upstream bump fails a
test loudly instead of the mapping table silently drifting. A conformance test
asserts the 0.3 copy is identical to upstream `core-spec/ossie-schema.json`, line endings normalized,
whenever `OSSIE_SPEC_ROOT` is set or a sibling `../ossie` checkout exists, and skips otherwise. Line
endings are normalized because this repository pins `* text=auto eol=lf` in `.gitattributes` and the
upstream checkout does not. The 0.2 copy is frozen: upstream no longer publishes it at that path.

Do not hand-edit either file; re-copy from the commit above and update this note.
