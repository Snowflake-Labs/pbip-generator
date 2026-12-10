# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""`DESCRIBE SEMANTIC VIEW` output -> IR.

The statement returns an EAV table, verified live against the `default` account:

    object_kind | object_name | parent_entity | property | property_value

Verified property sets per kind (295 rows on a test semantic view):

    TABLE          BASE_TABLE_{DATABASE_NAME,SCHEMA_NAME,NAME} | DEFINITION,
                   PRIMARY_KEY, SYNONYMS, COMMENT
    RELATIONSHIP   TABLE, FOREIGN_KEY, REF_TABLE, REF_KEY   (keys are JSON arrays;
                   no cardinality is reported, so it must be inferred)
    DIMENSION      TABLE, EXPRESSION, DATA_TYPE, SYNONYMS, COMMENT, ACCESS_MODIFIER
    FACT           as DIMENSION
    METRIC         as DIMENSION
    DERIVED_METRIC as METRIC but *without* TABLE - it references other metrics by name, so
                   its home table has to be inferred from what it references
    CONSTRAINT     TABLE, CONSTRAINT_TYPE (DISTINCT_RANGE), START_COLUMN, END_COLUMN --
                   the guarantee a range join relies on
    NULL           the view-level COMMENT

ASOF and range joins are not a kind of their own: they are a RELATIONSHIP whose `REF_KEY`
holds an object instead of a column name -- `{"column": ..., "type": "ASOF"}` for the ASOF
column, `{"start_column": ..., "end_column": ..., "type": "RANGE"}` for a range. Both are
refused by name (`PBIGEN013`/`PBIGEN014`) before a `Relationship` is constructed; read as plain
key lists they would otherwise become a nonsense equi-join on the object's text.

`SYNONYMS` is a JSON array string, same shape as `PRIMARY_KEY`/`FOREIGN_KEY`/`REF_KEY`
(verified live: `'["AOV","avg order value","average transaction value"]'`).

Two undocumented kinds also appear live: `EXTENSION` and `CUSTOM_INSTRUCTION` (the docs say
`CUSTOM_INSTRUCTIONS`), plus `AI_VERIFIED_QUERY`. This module is deliberately tolerant of
kinds and properties it does not know: an unrecognised row produces an INFO diagnostic
(`PBIGEN060` for a kind, `PBIGEN064` once per kind and property) and is skipped, never an
exception. Snowflake will add to this contract, and a generator that crashes
on an unfamiliar row is worse than one that ignores it and says so.

This module does not translate SQL and does not decide cardinality. It produces the raw graph;
`translate` and `passes` refine it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence

from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.extraction import ExtractedMetric, Extraction, NonAdditiveDimension
from pbipgen.ir import (
    AccessModifier,
    Column,
    ColumnRole,
    Model,
    Relationship,
    SummarizeBy,
    Synonym,
    Table,
)
from pbipgen.ir.relationship import NonEquiJoin

__all__ = [
    "ExtractedMetric",
    "Extraction",
    "extract",
    "non_equi_join_refusal",
    "non_equi_join_type",
    "parse_key_list",
    "parse_non_equi_join",
    "parse_synonyms",
]

# The five columns of the result set, in Snowflake's spelling.
ROW_KEYS = ("object_kind", "object_name", "parent_entity", "property", "property_value")

KNOWN_KINDS = frozenset(
    {"TABLE", "RELATIONSHIP", "DIMENSION", "FACT", "METRIC", "DERIVED_METRIC", "CONSTRAINT"}
)

# Kinds seen live that carry no modelling information. Ignored with a note rather than a
# warning: they are legitimate parts of a semantic view, just not ones Power BI can express.
IGNORED_KINDS = frozenset(
    {"EXTENSION", "CUSTOM_INSTRUCTION", "CUSTOM_INSTRUCTIONS", "AI_VERIFIED_QUERY"}
)


_MEMBER_PROPERTIES = frozenset(
    {"TABLE", "EXPRESSION", "DATA_TYPE", "SYNONYMS", "COMMENT", "ACCESS_MODIFIER"}
)

# The properties this adapter reads, per kind. Anything else is reported once per
# (kind, property) as `PBIGEN064` and dropped, so a property Snowflake adds is visible rather
# than silently lost.
KNOWN_PROPERTIES: Mapping[str, frozenset[str]] = {
    "TABLE": frozenset(
        {
            "BASE_TABLE_DATABASE_NAME",
            "BASE_TABLE_SCHEMA_NAME",
            "BASE_TABLE_NAME",
            "DEFINITION",
            "PRIMARY_KEY",
            "SYNONYMS",
            "COMMENT",
        }
    ),
    "RELATIONSHIP": frozenset({"TABLE", "FOREIGN_KEY", "REF_TABLE", "REF_KEY"}),
    "DIMENSION": _MEMBER_PROPERTIES,
    "FACT": _MEMBER_PROPERTIES,
    # `USING_RELATIONSHIPS` is a metric's `USING (rel, ...)` clause. The property name is
    # assumed from the YAML key, not yet seen in a live DESCRIBE; if Snowflake names it
    # otherwise, the real name is reported as PBIGEN064 rather than silently dropped.
    # `NON_ADDITIVE_DIMENSIONS` is a metric's `NON ADDITIVE BY (...)` clause (confirmed live:
    # `[{"table","dimension","order":"DESCENDING","null_order":"LAST"}]`); `parse_non_additive`
    # also accepts the YAML object form and the DDL text form.
    "METRIC": _MEMBER_PROPERTIES | {"USING_RELATIONSHIPS", "NON_ADDITIVE_DIMENSIONS"},
    "DERIVED_METRIC": _MEMBER_PROPERTIES | {"USING_RELATIONSHIPS", "NON_ADDITIVE_DIMENSIONS"},
    "CONSTRAINT": frozenset({"TABLE", "CONSTRAINT_TYPE", "START_COLUMN", "END_COLUMN"}),
}

# Properties known to carry nothing a Power BI model can express, so they are dropped without
# a note: a dimension's Cortex Search service, its enum flag and its sample values are Cortex
# Analyst retrieval aids.
IGNORED_PROPERTIES = frozenset(
    {
        "IS_ENUM",
        "SAMPLE_VALUES",
        "CORTEX_SEARCH_SERVICE_DATABASE_NAME",
        "CORTEX_SEARCH_SERVICE_SCHEMA_NAME",
        "CORTEX_SEARCH_SERVICE_NAME",
        "CORTEX_SEARCH_SERVICE_COLUMN_NAME",
    }
)


class RawObject:
    """One semantic-view object, with its properties pivoted out of the EAV rows."""

    __slots__ = ("kind", "name", "parent", "properties")

    def __init__(self, kind: str, name: str, parent: str) -> None:
        self.kind = kind
        self.name = name
        self.parent = parent
        self.properties: dict[str, str] = {}

    def get(self, key: str, default: str = "") -> str:
        return self.properties.get(key, default)

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"RawObject({self.kind}:{self.name} {sorted(self.properties)})"


def _as_str(value: object) -> str:
    return "" if value is None else str(value)


def pivot(rows: Iterable[Mapping[str, object]]) -> tuple[list[RawObject], list[Diagnostic]]:
    """Collapse EAV rows into one `RawObject` per (kind, name).

    Row order is not relied upon; objects come back in first-appearance order so downstream
    output is stable without needing a sort that would scramble the semantic view's own
    ordering.
    """
    objects: dict[tuple[str, str], RawObject] = {}
    diagnostics: list[Diagnostic] = []
    unknown_kinds: dict[str, int] = {}
    unknown_properties: dict[tuple[str, str], int] = {}

    for row in rows:
        kind = _as_str(row.get("object_kind")).upper()
        name = _as_str(row.get("object_name"))
        parent = _as_str(row.get("parent_entity"))
        prop = _as_str(row.get("property")).upper()
        value = _as_str(row.get("property_value"))

        # A NULL object_kind carries the view-level COMMENT. It is the only legitimate
        # unnamed, unkinded row.
        if not kind:
            if prop == "COMMENT":
                view_obj = objects.setdefault(("__VIEW__", ""), RawObject("__VIEW__", "", ""))
                view_obj.properties["COMMENT"] = value
            continue

        if kind in IGNORED_KINDS:
            unknown_kinds[kind] = unknown_kinds.get(kind, 0) + 1
            continue

        if kind not in KNOWN_KINDS:
            unknown_kinds[kind] = unknown_kinds.get(kind, 0) + 1
            continue

        obj = objects.setdefault((kind, name), RawObject(kind, name, parent))
        if not prop or prop in IGNORED_PROPERTIES:
            continue
        if prop not in KNOWN_PROPERTIES[kind]:
            unknown_properties[(kind, prop)] = unknown_properties.get((kind, prop), 0) + 1
            continue
        obj.properties[prop] = value

    for kind, count in sorted(unknown_kinds.items()):
        diagnostics.append(
            Diagnostic(
                code=Code.UNKNOWN_OBJECT_KIND,
                severity=Severity.INFO,
                subject=kind,
                message=(
                    f"{count} row(s) of kind {kind} were ignored; this kind carries no "
                    "information a Power BI model can express"
                ),
            )
        )
    for (kind, prop), count in sorted(unknown_properties.items()):
        diagnostics.append(
            Diagnostic(
                code=Code.UNKNOWN_PROPERTY,
                severity=Severity.INFO,
                subject=f"{kind}.{prop}",
                message=(
                    f"property {prop} on {count} {kind} object(s) is not one this adapter "
                    "reads; it was ignored"
                ),
            )
        )

    return list(objects.values()), diagnostics


def parse_key_list(
    value: str, *, on_fallback: Callable[[str], None] | None = None
) -> tuple[str, ...]:
    """Parse a `PRIMARY_KEY` / `FOREIGN_KEY` / `REF_KEY` / `SYNONYMS` value.

    Snowflake returns a JSON array (`'["ORDER_ID"]'`). Fall back to comma-splitting rather than
    raising: a hard failure here would lose every relationship (or every synonym) in the view
    because one of them was formatted unexpectedly. `on_fallback`, if given, is called with the
    raw text whenever that fallback path is taken, so a caller with diagnostics context can make
    the guess visible instead of silent (COR-7) -- this function itself stays diagnostics-free so
    it is usable, and testable, without one.
    """
    text = (value or "").strip()
    if not text:
        return ()
    if text.startswith("["):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(parsed, list):
                return tuple(str(p).strip() for p in parsed if str(p).strip())
    if on_fallback is not None:
        on_fallback(text)
    return tuple(p.strip().strip('"') for p in text.strip("[]").split(",") if p.strip())


_NON_ADDITIVE_CLAUSE = re.compile(
    r"(?:NON\s+ADDITIVE\s+)?(?P<aligned>ALIGNED\s+)?(?:BY\s*)?\((?P<body>.*)\)",
    re.IGNORECASE | re.DOTALL,
)
_ASCENDING = {"ASC", "ASCENDING"}
_DESCENDING = {"DESC", "DESCENDING"}


def parse_non_additive(value: str) -> tuple[tuple[NonAdditiveDimension, ...], bool] | None:
    """Parse a `NON_ADDITIVE_DIMENSIONS` value into its dimensions and its `ALIGNED` flag.

    Accepted, because the DESCRIBE form has not been seen live: a JSON array of objects in the
    YAML shape (`{"table", "dimension", "sort_direction", "null_order"}`), a JSON array of DDL
    items (`"tbl.dim DESC NULLS FIRST"`), or the DDL clause itself (`[ALIGNED BY] (tbl.dim, ...)`).
    `None` when the text fits none of them: the caller must refuse the metric then, because
    emitting it as an ordinary additive measure would give silently wrong totals.
    """
    text = (value or "").strip()
    if not text:
        return (), False
    aligned = False
    items: list[object]
    try:
        parsed: object = json.loads(text)
    except json.JSONDecodeError:
        clause = _NON_ADDITIVE_CLAUSE.fullmatch(text)
        if clause is not None:
            aligned = bool(clause.group("aligned"))
            text = clause.group("body")
        parsed = [p for p in text.split(",") if p.strip()]
    if isinstance(parsed, dict) and "dimensions" in parsed:
        aligned = bool(parsed.get("aligned"))
        parsed = parsed["dimensions"]
    if isinstance(parsed, (dict, str)):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return None
    items = list(parsed)
    dims: list[NonAdditiveDimension] = []
    for item in items:
        dim = _non_additive_item(item)
        if dim is None:
            return None
        dims.append(dim)
    return (tuple(dims), aligned) if dims else None


def _non_additive_item(item: object) -> NonAdditiveDimension | None:
    if isinstance(item, dict):
        fields = {str(k).casefold(): v for k, v in item.items()}
        name = str(fields.get("dimension") or fields.get("name") or "").strip()
        table = str(fields.get("table") or "").strip()
        if not table and "." in name:
            table, _, name = name.rpartition(".")
        raw_direction = fields.get("order") or fields.get("sort_direction") or "ascending"
        direction = str(raw_direction).strip().upper()
        nulls = str(fields.get("null_order") or "").strip().upper()
        words = [direction] + (["NULLS", nulls] if nulls else [])
        return _non_additive_words(table, name, words)
    if not isinstance(item, str):
        return None
    words = item.split()
    if not words:
        return None
    table, _, name = words[0].rpartition(".")
    return _non_additive_words(table, name, [w.upper() for w in words[1:]])


def _non_additive_words(table: str, name: str, words: list[str]) -> NonAdditiveDimension | None:
    name = name.strip().strip('"')
    table = table.strip().strip('"')
    if not name:
        return None
    descending = False
    if words and words[0] in _ASCENDING | _DESCENDING:
        descending = words.pop(0) in _DESCENDING
    nulls_last = not descending
    if words:
        if len(words) != 2 or words[0] != "NULLS" or words[1] not in ("FIRST", "LAST"):
            return None
        nulls_last = words[1] == "LAST"
    return NonAdditiveDimension(table, name, descending, nulls_last)


def non_equi_join_type(value: str) -> str:
    """`"ASOF"` or `"RANGE"` when a `REF_KEY` value describes a non-equi join, else `""`.

    The non-equi members are objects carrying a `type`. Snowflake has been seen to return them
    both as JSON objects inside the array and as JSON *strings* holding an object, so both are
    accepted.
    """
    text = (value or "").strip()
    if not text.startswith("["):
        return ""
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(parsed, list):
        return ""
    for element in parsed:
        if isinstance(element, str) and element.lstrip().startswith("{"):
            try:
                element = json.loads(element)
            except json.JSONDecodeError:
                continue
        if isinstance(element, dict):
            kind = str(element.get("type", "")).upper()
            if kind in ("ASOF", "RANGE"):
                return kind
    return ""


def parse_non_equi_join(
    ref_key: str, fks: Sequence[str], *, subject: str, from_table: str, to_table: str
) -> NonEquiJoin | None:
    """The `NonEquiJoin` a `REF_KEY` describes, or None when its shape is not the known one.

    Verified live: `["K", {"type":"ASOF","column":"EFF_D"}]` and
    `["K", {"type":"RANGE","start_column":"S","end_column":"E"}]`, the foreign key being
    `["K","D"]`. The special member is always last and pairs with the last foreign-key column.
    """
    try:
        parsed = json.loads(ref_key)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, list) or len(parsed) != len(fks) or not parsed:
        return None
    last = parsed[-1]
    if isinstance(last, str) and last.lstrip().startswith("{"):
        try:
            last = json.loads(last)
        except json.JSONDecodeError:
            return None
    if not isinstance(last, dict) or not all(isinstance(p, str) for p in parsed[:-1]):
        return None
    to_columns = tuple(str(p) for p in parsed[:-1])
    common = (subject, from_table, to_table, tuple(fks[:-1]), to_columns, fks[-1])
    kind = str(last.get("type", "")).upper()
    if kind == "ASOF" and isinstance(last.get("column"), str):
        return NonEquiJoin(kind, *common, asof_column=last["column"])
    start, end = last.get("start_column"), last.get("end_column")
    if kind == "RANGE" and isinstance(start, str) and isinstance(end, str):
        return NonEquiJoin(kind, *common, start_column=start, end_column=end)
    return None


def non_equi_join_refusal(
    join_type: str, subject: str, *, from_table: str, to_table: str, detail: str
) -> Diagnostic:
    """The `PBIGEN013`/`PBIGEN014` refusal, shared with the OSSIE reader."""
    asof = join_type == "ASOF"
    return Diagnostic(
        code=Code.UNSUPPORTED_ASOF_JOIN if asof else Code.UNSUPPORTED_RANGE_JOIN,
        severity=Severity.ERROR,
        subject=subject,
        message=(
            f"{'an ASOF' if asof else 'a range'} relationship "
            f"({from_table} -> {to_table}) has no Power BI equivalent: "
            "a relationship there is an equality on one column; the relationship was not emitted"
        ),
        detail=detail,
        remedy=(
            "materialise the matched key as a column of the fact table (for example in a view "
            "the logical table is defined over) and relate on that with an ordinary equality"
        ),
    )


def parse_synonyms(
    value: str, *, on_fallback: Callable[[str], None] | None = None
) -> tuple[Synonym, ...]:
    return tuple(Synonym(term=t) for t in parse_key_list(value, on_fallback=on_fallback))


def _summarize_for(role: ColumnRole, data_type: str) -> SummarizeBy:
    """Default aggregation for a column: always `NONE`.

    Verified live against Tabular Editor 3's Best Practice Analyzer ("Do not summarize numeric
    columns"), run as part of the `te bpa` gate: a numeric fact column left summable
    creates an implicit measure that duplicates whatever explicit measure this generator
    already produces for it (a translated METRIC, or `passes/facts.py`'s auto-generated `_SUM`
    measure), and the two can silently diverge if one is later edited by hand in Desktop while
    the other is regenerated. Every column is therefore inert; a fact's aggregation is always a
    named, DAX-visible measure.
    """
    return SummarizeBy.NONE


def _access_modifier(value: str) -> AccessModifier:
    return AccessModifier.PRIVATE if (value or "").upper() == "PRIVATE" else AccessModifier.PUBLIC


def extract(
    rows: Iterable[Mapping[str, object]],
    *,
    view_fqn: str,
    model_name: str = "",
) -> Extraction:
    """Build an `Extraction` from `DESCRIBE SEMANTIC VIEW` rows.

    `view_fqn` is used for diagnostic subjects and for the model's provenance, not for
    querying -- the generated model never queries the semantic view itself.
    """
    objects, diagnostics = pivot(rows)

    def _key_list_fallback_notice(subject: str, field: str) -> Callable[[str], None]:
        """`parse_key_list`/`parse_synonyms`'s `on_fallback`: make a silent comma-split guess
        visible (COR-7), the same "report every guess" standard `passes/typecheck.py` follows."""

        def _notice(raw: str) -> None:
            diagnostics.append(
                Diagnostic(
                    code=Code.KEY_LIST_FALLBACK_SPLIT,
                    severity=Severity.INFO,
                    subject=subject,
                    message=(
                        f"{field} could not be parsed as a JSON array; fell back to splitting "
                        "on commas, which is wrong for any key/synonym that itself contains one"
                    ),
                    detail=raw,
                )
            )

        return _notice

    view_comment = ""
    raw_tables: list[RawObject] = []
    raw_rels: list[RawObject] = []
    members: list[RawObject] = []

    for obj in objects:
        if obj.kind == "__VIEW__":
            view_comment = obj.get("COMMENT")
        elif obj.kind == "TABLE":
            raw_tables.append(obj)
        elif obj.kind == "RELATIONSHIP":
            raw_rels.append(obj)
        elif obj.kind == "CONSTRAINT":
            # Only meaningful to a range join, which is refused below; nothing to model.
            continue
        else:
            members.append(obj)

    # --- columns and metrics, grouped by their owning logical table ---
    columns_by_table: dict[str, list[Column]] = {}
    metrics: list[ExtractedMetric] = []

    for obj in members:
        access = _access_modifier(obj.get("ACCESS_MODIFIER"))
        table = obj.get("TABLE")
        data_type = obj.get("DATA_TYPE")
        expression = obj.get("EXPRESSION")
        comment = obj.get("COMMENT")
        synonyms = parse_synonyms(
            obj.get("SYNONYMS"),
            on_fallback=_key_list_fallback_notice(f"{view_fqn}.{obj.name}", "SYNONYMS"),
        )

        if obj.kind in ("METRIC", "DERIVED_METRIC"):
            is_derived = obj.kind == "DERIVED_METRIC"
            non_additive = parse_non_additive(obj.get("NON_ADDITIVE_DIMENSIONS"))
            if non_additive is None:
                diagnostics.append(
                    Diagnostic(
                        code=Code.UNSUPPORTED_NON_ADDITIVE_BY,
                        severity=Severity.ERROR,
                        subject=f"{view_fqn}.{obj.name}",
                        message=(
                            f"metric {obj.name}'s NON ADDITIVE BY clause could not be read; "
                            "emitting it as an additive measure would give wrong totals, so it "
                            "was not emitted"
                        ),
                        detail=obj.get("NON_ADDITIVE_DIMENSIONS"),
                        remedy="report the DESCRIBE value so the parser can be extended",
                    )
                )
                continue
            metric = ExtractedMetric(
                name=obj.name,
                sql=expression,
                data_type=data_type,
                comment=comment,
                table=table,
                is_derived=is_derived,
                access_modifier=access,
                synonyms=synonyms,
                using_relationships=parse_key_list(
                    obj.get("USING_RELATIONSHIPS"),
                    on_fallback=_key_list_fallback_notice(
                        f"{view_fqn}.{obj.name}", "USING_RELATIONSHIPS"
                    ),
                ),
                non_additive=non_additive[0],
                non_additive_aligned=non_additive[1],
            )
            if metric.is_private:
                # A PRIVATE member is not part of the queryable surface, so it must not become
                # a visible measure. It remains available as an input to a derived metric, which
                # is exactly why it is recorded rather than dropped -- `passes/measures.py` emits
                # it hidden when a public metric depends on it.
                diagnostics.append(
                    Diagnostic(
                        code=Code.PRIVATE_MEMBER_EXCLUDED,
                        severity=Severity.INFO,
                        subject=f"{view_fqn}.{obj.name}",
                        message=(
                            "ACCESS_MODIFIER=PRIVATE, so it is excluded from the model surface; "
                            "it is emitted as a hidden measure only if a public metric uses it"
                        ),
                    )
                )
            metrics.append(metric)
            continue

        # DIMENSION / FACT become columns.
        role = ColumnRole.FACT if obj.kind == "FACT" else ColumnRole.DIMENSION
        if not table:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=f"{view_fqn}.{obj.name}",
                    message=f"{obj.kind} has no TABLE property and cannot be placed; skipped",
                )
            )
            continue

        columns_by_table.setdefault(table, []).append(
            Column(
                name=obj.name,
                data_type=data_type,
                expression=expression,
                comment=comment,
                role=role,
                summarize_by=_summarize_for(role, data_type),
                access_modifier=access,
                synonyms=synonyms,
            )
        )

    # --- tables ---
    tables: list[Table] = []
    for obj in raw_tables:
        base_name = obj.get("BASE_TABLE_NAME")
        definition = obj.get("DEFINITION")
        columns = columns_by_table.pop(obj.name, [])

        if not base_name and not definition:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.ERROR,
                    subject=f"{view_fqn}.{obj.name}",
                    message=(
                        "logical table has neither BASE_TABLE_NAME nor DEFINITION; there is "
                        "nothing to select from, so the table is omitted"
                    ),
                )
            )
            continue

        if not base_name:
            diagnostics.append(
                Diagnostic(
                    code=Code.TABLE_FROM_DEFINITION,
                    severity=Severity.INFO,
                    subject=f"{view_fqn}.{obj.name}",
                    message=(
                        "logical table is defined by a SQL query rather than a base table; "
                        "its definition becomes the partition's inner query"
                    ),
                    detail=definition[:200],
                )
            )

        primary_key = parse_key_list(
            obj.get("PRIMARY_KEY"),
            on_fallback=_key_list_fallback_notice(f"{view_fqn}.{obj.name}", "PRIMARY_KEY"),
        )
        if not primary_key:
            # Cardinality has to be inferred, and without a declared key the inference is a
            # guess. Say so: 29 tables in the development corpus are in this position.
            diagnostics.append(
                Diagnostic(
                    code=Code.MISSING_PRIMARY_KEY,
                    severity=Severity.WARNING,
                    subject=f"{view_fqn}.{obj.name}",
                    message=(
                        "no PRIMARY_KEY declared, so relationship cardinality on this table "
                        "cannot be verified and is assumed many-to-one"
                    ),
                    remedy="declare a PRIMARY KEY on the logical table in the semantic view",
                )
            )

        # De-duplicate case-insensitively; the IR would otherwise refuse to construct.
        deduped: list[Column] = []
        seen: dict[str, str] = {}
        for col in columns:
            key = col.name.casefold()
            if key in seen:
                diagnostics.append(
                    Diagnostic(
                        code=Code.DUPLICATE_COLUMN_DROPPED,
                        severity=Severity.WARNING,
                        subject=f"{view_fqn}.{obj.name}.{col.name}",
                        message=(
                            f"duplicate column name (conflicts with {seen[key]!r}); the "
                            "later definition was dropped"
                        ),
                    )
                )
                continue
            seen[key] = col.name
            deduped.append(col)

        tables.append(
            Table(
                name=obj.name,
                columns=tuple(deduped),
                # A DEFINITION-backed logical table has no base table, so Snowflake never
                # reports a BASE_TABLE_DATABASE_NAME for it -- but its partition still needs a
                # database to navigate `Snowflake.Databases(...)` into before running
                # `Value.NativeQuery`. Falling back to the semantic view's own database (proven
                # live: a bare `Value.NativeQuery(Source, ...)` with no navigation step fails
                # with "Native queries aren't supported by this value" against the Fabric cloud
                # connector) keeps every partition -- base-table-backed or definition-backed --
                # on the same one-level-navigation shape.
                base_database=obj.get("BASE_TABLE_DATABASE_NAME") or _database_from_fqn(view_fqn),
                base_schema=obj.get("BASE_TABLE_SCHEMA_NAME"),
                base_name=base_name,
                definition_sql=definition,
                primary_key=primary_key,
                comment=obj.get("COMMENT"),
                synonyms=parse_synonyms(
                    obj.get("SYNONYMS"),
                    on_fallback=_key_list_fallback_notice(f"{view_fqn}.{obj.name}", "SYNONYMS"),
                ),
            )
        )

    # Columns whose TABLE names a logical table that does not exist.
    for orphan_table, orphan_cols in sorted(columns_by_table.items()):
        diagnostics.append(
            Diagnostic(
                code=Code.UNRESOLVED_REFERENCE,
                severity=Severity.WARNING,
                subject=f"{view_fqn}.{orphan_table}",
                message=(
                    f"{len(orphan_cols)} column(s) reference logical table {orphan_table!r}, "
                    "which is not defined in this view; skipped"
                ),
            )
        )

    # --- relationships ---
    table_names = {t.name.casefold() for t in tables}
    relationships: list[Relationship] = []
    non_equi_joins: list[NonEquiJoin] = []
    for obj in raw_rels:
        from_table = obj.get("TABLE")
        to_table = obj.get("REF_TABLE")
        join_type = non_equi_join_type(obj.get("REF_KEY"))
        if join_type:
            diagnostics.append(
                non_equi_join_refusal(
                    join_type,
                    f"{view_fqn}.{obj.name}",
                    from_table=str(obj.get("TABLE")),
                    to_table=str(obj.get("REF_TABLE")),
                    detail=str(obj.get("REF_KEY")),
                )
            )
            join = parse_non_equi_join(
                str(obj.get("REF_KEY")),
                parse_key_list(obj.get("FOREIGN_KEY")),
                subject=f"{view_fqn}.{obj.name}",
                from_table=str(from_table),
                to_table=str(to_table),
            )
            if join is not None:
                non_equi_joins.append(join)
            continue
        fks = parse_key_list(
            obj.get("FOREIGN_KEY"),
            on_fallback=_key_list_fallback_notice(f"{view_fqn}.{obj.name}", "FOREIGN_KEY"),
        )
        refs = parse_key_list(
            obj.get("REF_KEY"),
            on_fallback=_key_list_fallback_notice(f"{view_fqn}.{obj.name}", "REF_KEY"),
        )

        if not from_table or not to_table or not fks or not refs:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=f"{view_fqn}.{obj.name}",
                    message="relationship is missing TABLE/REF_TABLE/FOREIGN_KEY/REF_KEY; skipped",
                )
            )
            continue

        if from_table.casefold() not in table_names or to_table.casefold() not in table_names:
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=f"{view_fqn}.{obj.name}",
                    message=(
                        f"relationship references a table not defined in this view "
                        f"({from_table} -> {to_table}); skipped"
                    ),
                )
            )
            continue

        if len(fks) != len(refs):
            diagnostics.append(
                Diagnostic(
                    code=Code.UNRESOLVED_REFERENCE,
                    severity=Severity.WARNING,
                    subject=f"{view_fqn}.{obj.name}",
                    message=(
                        f"FOREIGN_KEY has {len(fks)} column(s) but REF_KEY has {len(refs)}; "
                        "the relationship is malformed and was skipped"
                    ),
                )
            )
            continue

        # Composite keys are left un-reduced here. Power BI has no composite relationship, but
        # synthesising the surrogate key is a passes/ concern because it has to add a column to
        # both tables.
        relationships.append(
            Relationship(
                from_table=from_table,
                from_column=fks[0] if len(fks) == 1 else "",
                to_table=to_table,
                to_column=refs[0] if len(refs) == 1 else "",
                source_columns=fks,
                ref_columns=refs,
                source_name=obj.name,
            )
        )

    model = Model(
        name=model_name or _view_name_from_fqn(view_fqn),
        tables=tuple(tables),
        relationships=tuple(relationships),
        diagnostics=tuple(diagnostics),
        description=view_comment,
        source_fqn=view_fqn,
    )
    extraction = Extraction(model=model, metrics=metrics)
    extraction.non_equi_joins.extend(non_equi_joins)
    return extraction


def _view_name_from_fqn(view_fqn: str) -> str:
    """The unquoted final identifier of a dotted, possibly-quoted FQN.

    A plain `view_fqn.split(".")[-1]` breaks on a quoted identifier (`"DB"."SCHEMA"."VIEW"`
    yields `'"VIEW"'`, quotes attached, which `DAX_FORBIDDEN_NAME_CHARS` then rejects) and is
    unsound in general, since a quoted identifier can itself contain a `.`. `sqlglot` already
    parses this shape correctly and is already a dependency this codebase leans on for
    identifier/SQL handling elsewhere (e.g. `passes/directquery_pushdown.py`).
    """
    if not view_fqn:
        return "SemanticModel"
    return exp.to_table(view_fqn, dialect="snowflake").name


def _database_from_fqn(view_fqn: str) -> str:
    """The unquoted database of a dotted, possibly-quoted FQN (a quoted part may contain `.`)."""
    return exp.to_table(view_fqn, dialect="snowflake").catalog or view_fqn.split(".")[0]


def rows_from_records(records: Iterable[Sequence[object | None]]) -> list[dict[str, object]]:
    """Adapt positional rows (as a cursor yields them) to the keyed shape `extract` wants."""
    out: list[dict[str, object]] = []
    for record in records:
        padded = list(record) + [None] * (len(ROW_KEYS) - len(record))
        out.append(dict(zip(ROW_KEYS, padded[: len(ROW_KEYS)], strict=True)))
    return out
