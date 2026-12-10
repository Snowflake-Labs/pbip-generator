# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Apache OSSIE YAML/JSON -> the shared IR.

OSSIE's object model (a root `SemanticModel` with `datasets[].fields[]`, `datasets[].metrics[]`,
`relationships[]` and model-scoped `metrics[]`) is close to a subset of Snowflake's semantic view,
but not identical. This module lowers it onto the exact `Extraction`/`ExtractedMetric` shape that
`adapters/snowflake/describe.py` produces, so everything downstream (`passes/build.py`,
`translate/dax.py`, `serialize/`) runs unchanged for either input format. That reuse is the whole
reason OSSIE is a second *front end* rather than a second pipeline.

The work is split across four modules so that one lowering path serves both schema versions:

| Module | Job |
|---|---|
| `versions.py` | which schema a document declares; a 0.2 document rewritten into 0.3 shape |
| `expressions.py` | dialect choice, OSSIE_SQL_2026 checks, `AGG` and name resolution |
| `vendor.py` | `nonportable_extensions` (sidecar, POWER_BI keys) and `ai_context` |
| `reader.py` | datasets, fields, keys, relationships and metrics -> IR |

## Versions

`0.3.0.dev0` is read natively; another `0.3.x` label is read as that schema with `PBIGEN065`
(WARNING). A `0.2.x` document is converted by `versions.normalize_v02` -- whose `model_index`
selects among its `semantic_model` entries -- and carries `PBIGEN075` (deprecated). Any other
label is refused with `PBIGEN065` (ERROR) rather than read against a schema this reader was never
checked against. Every object is checked against *its own version's* schema properties
(`PBIGEN064`).

## Where each metric lives

A **dataset-scoped** metric (`datasets[].metrics[]`, 0.3) has an explicit home table: its
unqualified names are that dataset's fields, and it is extracted with `table=<dataset>`. A
`source.column` reference is reused through the field that exposes it or materialised as a hidden
column (`PBIGEN078`). Two datasets may each declare a metric of the same name; Power BI measure
names are model-wide, so the second is emitted as `<DATASET>_<METRIC>` (`PBIGEN071` WARNING), and
`AGG` references follow the rename.

A **model-scoped** metric has no home table, exactly like a Snowflake `DERIVED_METRIC`, so it is
extracted with `is_derived=True` and `passes/measures.py` infers the home table from its
references. In 0.3 its references are `dataset.field` (rewritten to the canonical `DATASET.FIELD`
spelling, `fields_qualified=True`) and `AGG(dataset.metric)`, which becomes a reference to that
metric's measure -- resolved measure-first, ordered and cycle-checked (`PBIGEN010`) like any
other derived metric.

## Keys

`primary_key` and each `unique_keys` entry must name declared fields, each once. A key that does
not is dropped with `PBIGEN079`. Both kinds are kept on the IR `Table`, since a relationship whose
`to_columns` match *either* has a verified one side; `PBIGEN040` (no primary key) is raised only
when a dataset declares neither.

## Gaps are diagnostics, never silence

OSSIE has no ASOF/range join, but a key list carrying DESCRIBE's ASOF/range `REF_KEY` objects (a
document converted from a semantic view) is refused by name, as `describe.py` refuses it. There
is no access-modifier concept (every field and metric is PUBLIC). The `Opaque` datatype has no
Power BI representation (`PBIGEN067`). Every object that is not emitted carries an ERROR saying
why -- `Severity`'s own rule -- including the ones that used to vanish quietly: no expression
(`PBIGEN070`), a case-insensitive duplicate name (`PBIGEN071`), extra 0.2 `semantic_model`
entries (`PBIGEN072`), and a mistyped key (`PBIGEN064`). Extensions with no Power BI home are
kept in the `.pbipgen/extensions.json` sidecar (`PBIGEN074`, INFO).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

from pbipgen.adapters.ossie.expressions import (
    DatasetScope,
    MaterialisedColumn,
    check_field_expression,
    resolve_expression,
    rewrite_dataset_metric,
    rewrite_model_metric,
)
from pbipgen.adapters.ossie.vendor import read_annotations
from pbipgen.adapters.ossie.versions import (
    V02,
    V03,
    check_properties,
    detect_version,
    normalize_v02,
)
from pbipgen.adapters.snowflake.describe import non_equi_join_refusal, non_equi_join_type
from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.extraction import ExtractedMetric, Extraction
from pbipgen.ir import AccessModifier, Column, ColumnRole, Model, Relationship, SummarizeBy, Table
from pbipgen.translate import typemap

# The version this reader is written against; 0.2 is still read (see `SUPPORTED_VERSIONS`).
SUPPORTED_VERSION = V03
SUPPORTED_VERSIONS = (V03, V02)

_NUMERIC_DATATYPES = frozenset({"Integer", "Decimal", "Float"})


def _column_role(datatype: str, dimension: Mapping[str, Any] | None) -> ColumnRole:
    """A DIMENSION when dimension metadata is present; otherwise infer from datatype.

    OSSIE's `Field` carries no DIMENSION/FACT kind the way a Snowflake semantic view's
    `DESCRIBE` output does. Explicit `dimension` metadata takes precedence; for unmarked fields,
    numeric datatypes are inferred as facts and all other datatypes as dimensions.
    """
    if dimension is not None:
        return ColumnRole.DIMENSION
    return ColumnRole.FACT if datatype in _NUMERIC_DATATYPES else ColumnRole.DIMENSION


def _summarize_for(role: ColumnRole) -> SummarizeBy:
    # Always NONE regardless of role -- see adapters/snowflake/describe.py's `_summarize_for`
    # for why (verified live against Tabular Editor's BPA: a fact's aggregation is always a
    # named measure, never an implicit column summation).
    return SummarizeBy.NONE


# Ported from ossie's own TMSL/TMDL converter (`ossie_to_semantic_model.py:150-152, 477-533`,
# commit faa0281), which reached the same conclusion from the other direction. A delimited part
# may legally contain spaces and punctuation, so only *undelimited* parts are held to the bare
# identifier rule -- the previous `" " not in text` test rejected `"My DB"."My Schema"."My Table"`
# outright and routed the whole string to `definition_sql`, forcing native-query mode for a table
# reference that navigates perfectly well.
_TABLE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$@#]*$")
_DELIMITED_RE = re.compile(r'^\[([^\]]+)\]$|^"([^"]+)"$|^`([^`]+)`$')
_QUERY_START_RE = re.compile(r"^\s*(select|with)\b", re.IGNORECASE)


def _split_qualified_name(source: str) -> list[str]:
    """Split on dots outside square-bracket, double-quote, or backtick delimiters.

    `str.split(".")` cannot do this: `"My.Database"."My Table"` is two parts, not three. The
    `closing` sentinel is what makes a dot inside a delimiter ordinary text.
    """
    parts: list[str] = []
    current = ""
    closing: str | None = None
    for char in source:
        if closing:
            current += char
            if char == closing:
                closing = None
        elif char in ('"', "`", "["):
            current += char
            closing = "]" if char == "[" else char
        elif char == ".":
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return parts


def _unquote(value: str) -> str:
    """A delimited identifier's inner text, or the value unchanged if it is not delimited."""
    match = _DELIMITED_RE.match(value.strip())
    return next(g for g in match.groups() if g is not None) if match else value.strip()


def _table_reference_parts(source: str) -> list[str] | None:
    """The identifier parts of a qualified table reference, or `None` if this is a query.

    `None` means "route it to `definition_sql`". Returning parts for something that is really a
    query would emit a `Table.NavigateTo` M step against a table that does not exist, which fails
    at refresh rather than at generate time -- so this function refuses anything it cannot prove
    is an identifier path: a `SELECT`/`WITH` opener, more than three parts, an undelimited part
    that is not a bare identifier, or an empty part.
    """
    if _QUERY_START_RE.match(source):
        return None
    raw = [part.strip() for part in _split_qualified_name(source)]
    if not raw or len(raw) > 3:
        return None
    parts: list[str] = []
    for part in raw:
        if _DELIMITED_RE.match(part) is None and not _TABLE_IDENTIFIER_RE.match(part):
            return None
        unquoted = _unquote(part)
        if not unquoted:
            return None
        parts.append(unquoted)
    return parts


def _split_source(source: str) -> tuple[str, str, str, str]:
    """`(database, schema, base_name, definition_sql)` from a Dataset's `source` field.

    OSSIE's schema documents `source` as "database.schema.table) or query" in one free-text
    string, with no separate field distinguishing the two. An identifier path -- bare or
    delimited with `[...]`, `"..."` or backticks -- is treated as a base table FQN; anything else
    is treated as a `definition_sql` query, the same as a Snowflake semantic view's
    `DEFINITION`-backed table.

    Padding a 1- or 2-part name is deliberately *not* ossie's `_padded_reference`: that inserts
    `dbo` and a placeholder database, which is right for a converter targeting SQL Server and
    wrong here. An unqualified part stays empty, and `serialize/m.py` composes the M source from
    whatever is present, so an under-qualified reference stays visibly under-qualified.
    """
    text = source.strip()
    if not text:
        return "", "", "", ""
    parts = _table_reference_parts(text)
    if parts is not None:
        if len(parts) == 3:
            return parts[0], parts[1], parts[2], ""
        if len(parts) == 2:
            return "", parts[0], parts[1], ""
        return "", "", parts[0], ""
    return "", "", "", text


def _deduplicate_by_name(
    raw_objects: list[Any], kind: str, scope: str, diagnostics: list[Diagnostic]
) -> list[Mapping[str, Any]]:
    """The objects whose names are unique case-insensitively, keeping the first of each pair.

    Power BI folds names case-insensitively, and the IR enforces that in `Table.__post_init__` and
    `Model.validate` by *raising*. A raise is right for a programming error inside the pipeline and
    wrong at the input boundary: two OSSIE fields called `amount` and `AMOUNT` are a document
    defect, and the reader's contract is to report a defect as a diagnostic, not to hand the caller
    a traceback. Dropping the later of each pair matches `PBIGEN045`'s existing first-wins rule.
    """
    kept: list[Mapping[str, Any]] = []
    seen: dict[str, str] = {}
    for raw in raw_objects:
        if not isinstance(raw, Mapping):
            continue
        name = str(raw.get("name", ""))
        key = name.casefold()
        if key in seen:
            diagnostics.append(
                Diagnostic(
                    code=Code.DUPLICATE_OBJECT_NAME,
                    severity=Severity.ERROR,
                    subject=f"{scope}.{name}" if scope else name,
                    message=(
                        f"a second {kind} named {name!r} collides case-insensitively with "
                        f"{seen[key]!r}; Power BI treats the two as one name, so the later one "
                        "is dropped"
                    ),
                    remedy=f"rename one of the two {kind}s in the OSSIE model",
                )
            )
            continue
        seen[key] = name
        kept.append(raw)
    return kept


def _empty(diagnostics: list[Diagnostic]) -> Extraction:
    return Extraction(model=Model(name="", diagnostics=tuple(diagnostics)), metrics=[])


def _version_drift(label: str, read_as: str, where: str) -> Diagnostic:
    return Diagnostic(
        code=Code.UNSUPPORTED_OSSIE_VERSION,
        severity=Severity.WARNING,
        subject=where,
        message=(
            f"declares version {label!r}; this reader was checked against {read_as!r} and read "
            "the document as that schema"
        ),
        remedy="verify the output; a property added in this version is reported and ignored",
    )


def _opaque(subject: str, kind: str) -> Diagnostic:
    return Diagnostic(
        code=Code.UNSUPPORTED_OPAQUE_DATATYPE,
        severity=Severity.ERROR,
        subject=subject,
        message=(
            "declares datatype Opaque, which has no Power BI representation; the "
            f"{kind} is omitted rather than guessed at"
        ),
        remedy=f"declare a concrete DataType for this {kind}",
    )


_DATATYPE_REMEDY = (
    "declare one of the schema's DataType values (String, Integer, Decimal, Float, Boolean, "
    "Date, Time, DateTime, DateTimeTz)"
)


def _metric_data_type(datatype: str, subject: str, diagnostics: list[Diagnostic]) -> str:
    """A metric's Snowflake-spelled type, or `""` (with a WARNING) when it is not an enum value.

    A metric's type only feeds its inferred format string, so an unknown one is left untyped
    rather than guessed: the measure is still emitted, just without a type-derived format
    (`PBIGEN122` can still read one from the DAX shape).
    """
    if typemap.ossie_to_pbi_type(datatype) is not None:
        return _ossie_datatype_to_snowflake_like(datatype)
    if datatype:
        diagnostics.append(
            Diagnostic(
                code=Code.UNKNOWN_DATA_TYPE,
                severity=Severity.WARNING,
                subject=subject,
                message=(
                    f"declares datatype {datatype!r}, which is not one of the OSSIE schema's "
                    "vendored enum values; the measure is emitted untyped"
                ),
                remedy=_DATATYPE_REMEDY,
            )
        )
    return ""


def _validate_key(
    raw_key: Any,
    label: str,
    dataset_name: str,
    columns: Mapping[str, str],
    diagnostics: list[Diagnostic],
) -> tuple[str, ...] | None:
    """`raw_key`'s field names in their declared spelling, or `None` (plus PBIGEN079).

    0.3 keys name *fields*, not source columns (spec "Datasets"), and each field at most once. A
    key that breaks either rule is dropped rather than half-applied: a key with an unknown member
    would verify a relationship against columns that are not the key.
    """

    def refuse(why: str) -> None:
        diagnostics.append(
            Diagnostic(
                code=Code.INVALID_KEY_DECLARATION,
                severity=Severity.WARNING,
                subject=dataset_name,
                message=f"{label} {why}; the key was ignored",
                detail=json.dumps(raw_key, default=str),
                remedy=f"list each key member once, by the name of a field on {dataset_name}",
            )
        )

    if not isinstance(raw_key, list) or not raw_key:
        refuse("is not a non-empty list of field names")
        return None
    names: list[str] = []
    for member in raw_key:
        canonical = columns.get(str(member).casefold())
        if canonical is None:
            refuse(f"names {member!r}, which is not an emitted field of {dataset_name}")
            return None
        if canonical in names:
            refuse(f"names {canonical!r} more than once")
            return None
        names.append(canonical)
    return tuple(names)


def _fields_by_source(columns: list[Column], dataset_name: str) -> dict[str, str]:
    """casefold(source column) -> the field whose expression is exactly that column."""
    found: dict[str, str] = {}
    for column in columns:
        if not column.expression:
            found.setdefault(column.name.casefold(), column.name)
            continue
        try:
            tree = sqlglot.parse_one(column.expression, read="snowflake")
        except SqlglotError:
            continue
        if not isinstance(tree, exp.Column) or tree.args.get("db") is not None:
            continue
        if tree.table and tree.table.casefold() != dataset_name.casefold():
            continue
        found.setdefault(tree.name.casefold(), column.name)
    return found


_UPPER_IDENTIFIER_RE = re.compile(r"^[A-Z_][A-Z0-9_$]*$")


def _materialised_column(added: MaterialisedColumn) -> Column:
    if added.name == added.source_column:
        expression = ""
    else:
        quoted = _UPPER_IDENTIFIER_RE.match(added.source_column) is None
        expression = exp.to_identifier(added.source_column, quoted=quoted).sql(dialect="snowflake")
    role = ColumnRole.FACT if typemap.is_numeric(added.data_type) else ColumnRole.DIMENSION
    return Column(
        name=added.name,
        data_type=added.data_type,
        expression=expression,
        role=role,
        summarize_by=_summarize_for(role),
        is_hidden=True,
        access_modifier=AccessModifier.PUBLIC,
    )


def _drop_dangling_sort(
    columns: list[Column], dataset_name: str, diagnostics: list[Diagnostic]
) -> list[Column]:
    """Clear a `sort_by_column` naming a field that was not emitted; TMDL would reject it."""
    emitted = {c.name.casefold() for c in columns}
    result: list[Column] = []
    for column in columns:
        if column.sort_by_column and column.sort_by_column.casefold() not in emitted:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNKNOWN_PROPERTY,
                    severity=Severity.WARNING,
                    subject=f"{dataset_name}.{column.name}",
                    message=(
                        f"POWER_BI sort_by_column {column.sort_by_column!r} names a field that "
                        "was not emitted; it was not applied"
                    ),
                    remedy="fix the sort field's own diagnostics first",
                )
            )
            column = replace(column, sort_by_column="")
        result.append(column)
    return result


def extract_ossie(
    document: Mapping[str, Any], *, model_index: int = 0, source_path: str = ""
) -> Extraction:
    """Build an `Extraction` from one parsed OSSIE YAML/JSON document.

    `document` is the whole top-level object: in 0.3 that is the semantic model itself; in 0.2 it
    is `{"version": ..., "semantic_model": [...]}`, and `model_index` selects which entry to
    lower. `model_index` means nothing for 0.3, so a nonzero value is refused there rather than
    ignored. `source_path` is used only for diagnostic subjects.
    """
    diagnostics: list[Diagnostic] = []
    where = source_path or "<document>"

    if not isinstance(document, Mapping):
        diagnostics.append(
            Diagnostic(
                code=Code.MALFORMED_OSSIE_DOCUMENT,
                severity=Severity.ERROR,
                subject=where,
                message=(
                    "expected a YAML/JSON mapping at the document root, found "
                    f"{type(document).__name__}"
                ),
                remedy="check the file is an OSSIE model document, not a list or a fragment",
            )
        )
        return _empty(diagnostics)

    version = detect_version(document)
    label = str(document.get("version", ""))
    raw_model: Mapping[str, Any]
    if version == V03:
        if label != V03:
            diagnostics.append(_version_drift(label, V03, where))
        if model_index != 0:
            diagnostics.append(
                Diagnostic(
                    code=Code.MALFORMED_OSSIE_DOCUMENT,
                    severity=Severity.ERROR,
                    subject=where,
                    message=(
                        f"model_index={model_index} was requested, but an OSSIE {V03} document "
                        "is exactly one semantic model"
                    ),
                    remedy="omit model_index for a 0.3 document",
                )
            )
            return _empty(diagnostics)
        if "semantic_model" in document and "datasets" not in document:
            # The 0.2 wrapper under a 0.3 label: reading on would report one unknown key and emit
            # an empty model, which looks like success.
            diagnostics.append(
                Diagnostic(
                    code=Code.MALFORMED_OSSIE_DOCUMENT,
                    severity=Severity.ERROR,
                    subject=where,
                    message=(
                        f"declares version {label!r} but wraps its model in `semantic_model:`, "
                        f"the 0.2 layout; in {V03} the document root is the semantic model"
                    ),
                    remedy=(
                        "move the model's keys to the document root, or declare the version the "
                        "document was written against"
                    ),
                )
            )
            return _empty(diagnostics)
        raw_model = document
    elif version == V02:
        if label != V02:
            diagnostics.append(_version_drift(label, V02, where))
        diagnostics.append(
            Diagnostic(
                code=Code.OSSIE_VERSION_DEPRECATED,
                severity=Severity.WARNING,
                subject=where,
                message=(
                    f"declares version {label!r}; upstream OSSIE retired 0.2 in favour of {V03}. "
                    "The document was converted and read, but 0.3-only constructs (dataset "
                    "metrics, AGG, portable `sql`) are unavailable to it"
                ),
                remedy=f"re-export the model as OSSIE {V03}",
            )
        )
        converted, normalize_diagnostics = normalize_v02(
            document, model_index=model_index, source_path=source_path
        )
        diagnostics.extend(normalize_diagnostics)
        if converted is None:
            return _empty(diagnostics)
        raw_model = converted
    else:
        diagnostics.append(
            Diagnostic(
                code=Code.UNSUPPORTED_OSSIE_VERSION,
                severity=Severity.ERROR,
                subject=where,
                message=(
                    f"declares version {label!r}; this reader reads {list(SUPPORTED_VERSIONS)} "
                    "and refuses anything else rather than guessing at a schema it has not been "
                    "checked against"
                ),
                remedy=f"pin the document to version: {V03!r}",
            )
        )
        return _empty(diagnostics)

    def check(raw: Mapping[str, Any], kind: str, subject: str) -> None:
        # A 0.2 document was already checked against its own schema by `normalize_v02`, which
        # also dropped the keys it reported; checking the converted copy would report them twice.
        if version == V03:
            check_properties(raw, kind, subject, diagnostics, version=V03)

    model_name = str(raw_model.get("name", "SemanticModel"))
    kept_extensions: list[tuple[str, str]] = []
    check(raw_model, "semantic_model", model_name)
    model_annotations = read_annotations(
        raw_model,
        kind="semantic_model",
        subject=model_name,
        diagnostics=diagnostics,
        kept=kept_extensions,
    )

    tables: list[Table] = []
    scopes: dict[str, DatasetScope] = {}
    metrics: list[ExtractedMetric] = []
    # casefold(measure name) -> emitted name, across every dataset: Power BI measure names are
    # model-wide even though each measure lives on one table.
    measure_names: dict[str, str] = {}

    raw_datasets = _deduplicate_by_name(
        list(raw_model.get("datasets") or []), "dataset", "", diagnostics
    )
    for raw_dataset in raw_datasets:
        dataset_name = str(raw_dataset.get("name", ""))
        database, schema, base_name, definition_sql = _split_source(
            str(raw_dataset.get("source", ""))
        )
        check(raw_dataset, "dataset", dataset_name)
        dataset_annotations = read_annotations(
            raw_dataset,
            kind="dataset",
            subject=dataset_name,
            diagnostics=diagnostics,
            kept=kept_extensions,
        )

        raw_fields = _deduplicate_by_name(
            list(raw_dataset.get("fields") or []), "field", dataset_name, diagnostics
        )
        field_names = {
            str(f.get("name", "")).casefold(): str(f.get("name", "")) for f in raw_fields
        }
        columns: list[Column] = []
        for raw_field in raw_fields:
            field_name = str(raw_field.get("name", ""))
            subject = f"{dataset_name}.{field_name}"
            datatype = str(raw_field.get("datatype", ""))
            check(raw_field, "field", subject)
            annotations = read_annotations(
                raw_field,
                kind="field",
                subject=subject,
                diagnostics=diagnostics,
                kept=kept_extensions,
                field_names=field_names,
            )

            if datatype == "Opaque":
                diagnostics.append(_opaque(subject, "field"))
                continue
            if typemap.ossie_to_pbi_type(datatype) is None:
                diagnostics.append(
                    Diagnostic(
                        code=Code.UNKNOWN_DATA_TYPE,
                        severity=Severity.ERROR,
                        subject=subject,
                        message=(
                            f"declares datatype {datatype!r}, which is not one of the OSSIE "
                            "schema's vendored enum values; the field is omitted rather than "
                            "guessed at as VARCHAR"
                        ),
                        remedy=_DATATYPE_REMEDY,
                    )
                )
                continue

            # No `allow_dax`: a field's expression is evaluated by the warehouse, where DAX does
            # not run. DAX reaching a column expression would be nonsense, not leniency.
            sql, _ = resolve_expression(
                raw_field.get("expression"),
                subject=subject,
                diagnostics=diagnostics,
                version=version,
            )
            if not sql or not check_field_expression(sql, subject=subject, diagnostics=diagnostics):
                continue

            role = _column_role(datatype, raw_field.get("dimension"))
            presentation = annotations.presentation
            columns.append(
                Column(
                    name=field_name,
                    data_type=_ossie_datatype_to_snowflake_like(datatype),
                    expression=sql if sql != field_name else "",
                    comment=annotations.description_or_instructions(
                        str(raw_field.get("description", ""))
                    ),
                    role=role,
                    summarize_by=_summarize_for(role),
                    is_hidden=bool(presentation.is_hidden),
                    access_modifier=AccessModifier.PUBLIC,
                    display_folder=presentation.display_folder,
                    sort_by_column=presentation.sort_by_column,
                    format_string=presentation.format_string,
                    synonyms=annotations.ai_context.synonyms,
                )
            )
        columns = _drop_dangling_sort(columns, dataset_name, diagnostics)

        if not base_name and not definition_sql:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.ERROR,
                    subject=dataset_name,
                    message="dataset has no usable `source`; there is nothing to select from",
                )
            )
            continue

        emitted_columns = {c.name.casefold(): c.name for c in columns}
        primary_key: tuple[str, ...] = ()
        if raw_dataset.get("primary_key") is not None:
            primary_key = (
                _validate_key(
                    raw_dataset.get("primary_key"),
                    "primary_key",
                    dataset_name,
                    emitted_columns,
                    diagnostics,
                )
                or ()
            )
        unique_keys: list[tuple[str, ...]] = []
        raw_unique = raw_dataset.get("unique_keys")
        if raw_unique is not None and not isinstance(raw_unique, list):
            _validate_key(raw_unique, "unique_keys", dataset_name, {}, diagnostics)
        for i, raw_key in enumerate(raw_unique if isinstance(raw_unique, list) else []):
            key = _validate_key(
                raw_key, f"unique_keys[{i}]", dataset_name, emitted_columns, diagnostics
            )
            if key is not None and key not in unique_keys and key != primary_key:
                unique_keys.append(key)
        if not primary_key and not unique_keys:
            # Cardinality has to be inferred, and without a declared key the inference is a
            # guess -- same rule `adapters/snowflake/describe.py` applies at extraction time.
            diagnostics.append(
                Diagnostic(
                    code=Code.MISSING_PRIMARY_KEY,
                    severity=Severity.WARNING,
                    subject=dataset_name,
                    message=(
                        "no primary_key or unique_keys declared, so relationship cardinality on "
                        "this table cannot be verified and is assumed many-to-one"
                    ),
                    remedy="declare a primary_key on the dataset in the OSSIE model",
                )
            )

        scope = DatasetScope(
            name=dataset_name,
            fields=dict(emitted_columns),
            fields_by_source=_fields_by_source(columns, dataset_name),
        )

        # Names first, so a rename is settled before any expression is read; then expressions.
        raw_metrics = _deduplicate_by_name(
            list(raw_dataset.get("metrics") or []), "metric", dataset_name, diagnostics
        )
        named: list[tuple[Mapping[str, Any], str]] = []
        for raw_metric in raw_metrics:
            declared = str(raw_metric.get("name", ""))
            subject = f"{dataset_name}.{declared}"
            if declared.casefold() in field_names:
                diagnostics.append(
                    Diagnostic(
                        code=Code.DUPLICATE_OBJECT_NAME,
                        severity=Severity.ERROR,
                        subject=subject,
                        message=(
                            f"metric {declared!r} has the same name as field "
                            f"{field_names[declared.casefold()]!r}; a dataset's fields and "
                            "metrics share one namespace, so the metric was not emitted"
                        ),
                        remedy="rename the metric or the field",
                    )
                )
                continue
            emitted = declared
            if declared.casefold() in measure_names:
                emitted = f"{dataset_name}_{declared}"
                if emitted.casefold() in measure_names or emitted.casefold() in field_names:
                    diagnostics.append(
                        Diagnostic(
                            code=Code.DUPLICATE_OBJECT_NAME,
                            severity=Severity.ERROR,
                            subject=subject,
                            message=(
                                f"metric {declared!r} is already a measure name, and so is its "
                                f"disambiguated name {emitted!r}; the metric was not emitted"
                            ),
                            remedy="rename one of the metrics",
                        )
                    )
                    continue
                diagnostics.append(
                    Diagnostic(
                        code=Code.DUPLICATE_OBJECT_NAME,
                        severity=Severity.WARNING,
                        subject=subject,
                        message=(
                            f"another dataset already declares a metric named {declared!r}; "
                            "Power BI measure names are model-wide, so this one is emitted as "
                            f"{emitted!r} (AGG references follow the rename)"
                        ),
                        remedy="give the metrics distinct names to control the measure names",
                    )
                )
            measure_names[emitted.casefold()] = emitted
            scope.metrics[declared.casefold()] = emitted
            named.append((raw_metric, emitted))

        taken_names = set(emitted_columns) | {m.casefold() for m in scope.metrics.values()}
        materialised: list[MaterialisedColumn] = []
        for raw_metric, emitted in named:
            declared = str(raw_metric.get("name", ""))
            subject = f"{dataset_name}.{declared}"
            datatype = str(raw_metric.get("datatype", ""))
            check(raw_metric, "metric", subject)
            annotations = read_annotations(
                raw_metric,
                kind="metric",
                subject=subject,
                diagnostics=diagnostics,
                kept=kept_extensions,
            )
            sql = ""
            dialect = ""
            if datatype == "Opaque":
                diagnostics.append(_opaque(subject, "metric"))
            else:
                sql, dialect = resolve_expression(
                    raw_metric.get("expression"),
                    subject=subject,
                    diagnostics=diagnostics,
                    version=version,
                    allow_dax=True,
                )
            if sql and dialect != "DAX":
                rewritten = rewrite_dataset_metric(
                    sql,
                    dataset=scope,
                    taken_names=taken_names,
                    subject=subject,
                    diagnostics=diagnostics,
                )
                if rewritten is None:
                    sql = ""
                else:
                    sql, added = rewritten
                    for column in added:
                        # Later metrics reuse the column rather than materialising it again.
                        scope.fields_by_source[column.source_column.casefold()] = column.name
                    materialised.extend(added)
            if not sql:
                # Not emitted, so an AGG naming it must not resolve to a measure that is absent.
                del scope.metrics[declared.casefold()]
                del measure_names[emitted.casefold()]
                continue
            metrics.append(
                ExtractedMetric(
                    name=emitted,
                    sql=sql,
                    data_type=_metric_data_type(datatype, subject, diagnostics),
                    comment=annotations.description_or_instructions(
                        str(raw_metric.get("description", ""))
                    ),
                    table=dataset_name,
                    is_derived=False,
                    access_modifier=AccessModifier.PUBLIC,
                    synonyms=annotations.ai_context.synonyms,
                    is_dax=dialect == "DAX",
                    format_string=annotations.presentation.format_string,
                    display_folder=annotations.presentation.display_folder,
                )
            )
        columns.extend(_materialised_column(m) for m in materialised)
        scopes[dataset_name.casefold()] = scope

        tables.append(
            Table(
                name=dataset_name,
                columns=tuple(columns),
                base_database=database,
                base_schema=schema,
                base_name=base_name,
                definition_sql=definition_sql,
                primary_key=primary_key,
                unique_keys=tuple(unique_keys),
                comment=dataset_annotations.description_or_instructions(
                    str(raw_dataset.get("description", ""))
                ),
                synonyms=dataset_annotations.ai_context.synonyms,
            )
        )

    tables_by_name = {t.name.casefold(): t for t in tables}
    relationships: list[Relationship] = []
    for raw_rel in raw_model.get("relationships") or []:
        if not isinstance(raw_rel, Mapping):
            continue
        rel_name = str(raw_rel.get("name", ""))
        check(raw_rel, "relationship", rel_name)
        read_annotations(
            raw_rel,
            kind="relationship",
            subject=rel_name,
            diagnostics=diagnostics,
            kept=kept_extensions,
        )
        from_table = str(raw_rel.get("from", ""))
        to_table = str(raw_rel.get("to", ""))
        raw_from = list(raw_rel.get("from_columns") or [])
        raw_to = list(raw_rel.get("to_columns") or [])

        join_type = non_equi_join_type(json.dumps(raw_from + raw_to))
        if join_type:
            # The schema has no ASOF/range join, but a document converted from a semantic view
            # can still carry DESCRIBE's REF_KEY shape. Lowering the bound as if it were an
            # equi-join key would emit a relationship that matches nothing.
            diagnostics.append(
                non_equi_join_refusal(
                    join_type,
                    rel_name,
                    from_table=from_table,
                    to_table=to_table,
                    detail=json.dumps({"from_columns": raw_from, "to_columns": raw_to}),
                )
            )
            continue

        from_columns = tuple(str(c) for c in raw_from)
        to_columns = tuple(str(c) for c in raw_to)
        if not from_columns or len(from_columns) != len(to_columns):
            diagnostics.append(
                Diagnostic(
                    code=Code.MALFORMED_OSSIE_DOCUMENT,
                    severity=Severity.ERROR,
                    subject=rel_name,
                    message=(
                        f"relationship pairs {len(from_columns)} from_columns with "
                        f"{len(to_columns)} to_columns; it was not emitted"
                    ),
                    detail=f"from_columns={list(from_columns)} to_columns={list(to_columns)}",
                    remedy="list one to_column per from_column, in the same order",
                )
            )
            continue

        source_table = tables_by_name.get(from_table.casefold())
        target_table = tables_by_name.get(to_table.casefold())
        if source_table is None or target_table is None:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=rel_name,
                    message=(
                        f"relationship references a dataset not defined in this model "
                        f"({from_table} -> {to_table}); skipped"
                    ),
                )
            )
            continue

        # Relationship columns name fields; use each field's declared spelling so the key match
        # in `passes/relationships` is not defeated by case alone.
        def canonical(table: Table, name: str) -> str:
            column = table.column(name)
            return column.name if column is not None else name

        from_columns = tuple(canonical(source_table, c) for c in from_columns)
        to_columns = tuple(canonical(target_table, c) for c in to_columns)
        relationships.append(
            Relationship(
                from_table=source_table.name,
                from_column=from_columns[0] if len(from_columns) == 1 else "",
                to_table=target_table.name,
                to_column=to_columns[0] if len(to_columns) == 1 else "",
                source_columns=from_columns,
                ref_columns=to_columns,
                source_name=rel_name,
            )
        )

    raw_model_metrics = _deduplicate_by_name(
        list(raw_model.get("metrics") or []), "metric", "", diagnostics
    )
    for raw_metric in raw_model_metrics:
        metric_name = str(raw_metric.get("name", ""))
        datatype = str(raw_metric.get("datatype", ""))
        check(raw_metric, "metric", metric_name)
        annotations = read_annotations(
            raw_metric,
            kind="metric",
            subject=metric_name,
            diagnostics=diagnostics,
            kept=kept_extensions,
        )
        if metric_name.casefold() in measure_names:
            diagnostics.append(
                Diagnostic(
                    code=Code.DUPLICATE_OBJECT_NAME,
                    severity=Severity.ERROR,
                    subject=metric_name,
                    message=(
                        f"model-scoped metric {metric_name!r} has the same name as the "
                        f"dataset-scoped measure {measure_names[metric_name.casefold()]!r}; "
                        "Power BI measure names are model-wide, so it was not emitted"
                    ),
                    remedy="rename one of the two metrics",
                )
            )
            continue
        if datatype == "Opaque":
            diagnostics.append(_opaque(metric_name, "metric"))
            continue

        # A metric becomes a `measure`, which is the one place a DAX expression has a destination.
        sql, dialect = resolve_expression(
            raw_metric.get("expression"),
            subject=metric_name,
            diagnostics=diagnostics,
            version=version,
            allow_dax=True,
        )
        if not sql:
            continue
        # 0.2 has no scoping rules to apply: its metrics name columns however they like and
        # `passes/measures.py` resolves them as it always has.
        fields_qualified = version == V03 and dialect != "DAX"
        if fields_qualified:
            qualified_sql = rewrite_model_metric(
                sql, datasets=scopes, subject=metric_name, diagnostics=diagnostics
            )
            if qualified_sql is None:
                continue
            sql = qualified_sql
        measure_names[metric_name.casefold()] = metric_name
        metrics.append(
            ExtractedMetric(
                name=metric_name,
                sql=sql,
                data_type=_metric_data_type(datatype, metric_name, diagnostics),
                comment=annotations.description_or_instructions(
                    str(raw_metric.get("description", ""))
                ),
                table="",
                # A model-scoped metric has no home table -- see the module docstring.
                is_derived=True,
                access_modifier=AccessModifier.PUBLIC,
                synonyms=annotations.ai_context.synonyms,
                # Provenance is carried, not re-inferred. `passes/measures.py` cannot tell DAX from
                # SQL by looking at the text -- `SUM(AMT)` is valid as either -- and guessing is how
                # a hand-written formula would end up in front of a translator built for the other
                # language. The diagnostic that records the formula as unverified (`PBIGEN073`) is
                # raised there, at the point where the whitelist would otherwise have applied.
                is_dax=dialect == "DAX",
                format_string=annotations.presentation.format_string,
                display_folder=annotations.presentation.display_folder,
                fields_qualified=fields_qualified,
            )
        )

    model = Model(
        name=model_name,
        extensions=tuple(kept_extensions),
        tables=tuple(tables),
        relationships=tuple(relationships),
        diagnostics=tuple(diagnostics),
        description=model_annotations.description_or_instructions(
            str(raw_model.get("description", ""))
        ),
        source_fqn=source_path or model_name,
    )
    return Extraction(model=model, metrics=metrics)


def _ossie_datatype_to_snowflake_like(datatype: str) -> str:
    """A Snowflake-spelled type string, so `translate/typemap.snowflake_to_pbi_type` (already
    exhaustively tested) can be reused unchanged rather than duplicating its logic for OSSIE.

    Deliberately not `translate/typemap.ossie_to_pbi_type` directly here: this reader produces
    plain IR `Column`/`ExtractedMetric` objects, and `serialize/tmdl.py` always calls
    `snowflake_to_pbi_type` on `Column.data_type` regardless of which adapter produced it, so
    the OSSIE type name is translated to its Snowflake-spelled equivalent once, here, at the
    input boundary.
    """
    return {
        "String": "VARCHAR",
        "Integer": "NUMBER(38,0)",
        "Decimal": "NUMBER(38,8)",
        "Float": "FLOAT",
        "Boolean": "BOOLEAN",
        "Date": "DATE",
        "Time": "TIME",
        "DateTime": "TIMESTAMP_NTZ",
        "DateTimeTz": "TIMESTAMP_TZ",
    }.get(datatype, "VARCHAR")


def load_ossie_file(path: str, *, model_index: int = 0) -> Extraction:
    """Read an OSSIE YAML (or JSON) file from disk and lower it to an `Extraction`.

    YAML is a superset of JSON, so `yaml.safe_load` handles both without a format sniff.
    """
    import yaml

    with open(path, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    return extract_ossie(document, model_index=model_index, source_path=path)


__all__ = ["SUPPORTED_VERSION", "SUPPORTED_VERSIONS", "extract_ossie", "load_ossie_file"]
