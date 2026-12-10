# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Composite-key synthesis.

Power BI has no composite relationships, and may not even have the join column at all (a
RELATIONSHIP can reference a base-table column that was never declared as a DIMENSION or FACT).
This is the part of the `relationships` package that actually earns its existence: the semantic
view reports neither of the two problems `_resolve_join_columns` checks for, so nothing upstream can
resolve them.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, ColumnRole, Model, Relationship, SummarizeBy, Table
from pbipgen.translate.column_dax import resolve_bare_reference, translate_surrogate_key

# Separator for synthesised composite keys. ASCII 31 (unit separator) is used because it cannot
# occur in real data values, so the concatenation can never be ambiguous: joining ("A|B", "C")
# and ("A", "B|C") would collide under any printable separator.
COMPOSITE_KEY_SEPARATOR_SQL = "CHAR(31)"
COMPOSITE_KEY_PREFIX = "_PBI_KEY_"


def _composite_key_name(columns: Sequence[str]) -> str:
    """Deterministic surrogate-key column name.

    Derived from the column names rather than a counter, so that the same composite key in two
    different generations produces the same column name and golden files stay stable.
    """
    return COMPOSITE_KEY_PREFIX + "_".join(c.upper() for c in columns)


def _concat_expression(columns: Sequence[str]) -> str:
    """The SQL that produces a surrogate key from one or more source columns.

    `TO_VARCHAR` on every part, always -- including the single-column case. The two sides of a
    Power BI relationship must have the same data type, and casting both to VARCHAR guarantees
    that without needing to introspect either base table. A key column is hidden, so its
    display type is irrelevant.
    """
    parts = ", ".join(f'TO_VARCHAR("{c}")' for c in columns)
    if len(columns) == 1:
        return f'TO_VARCHAR("{columns[0]}")'
    return f"CONCAT_WS({COMPOSITE_KEY_SEPARATOR_SQL}, {parts})"


def resolve_declared_column(table: Table, base_column: str) -> Column | None:
    """The declared column of `table` that carries base-table column `base_column`, or None.

    Matches by name first, then by expression. A semantic view routinely renames a key on the
    way out -- `RELATIONSHIP ... (LOCATION_CD)` against `DIMENSION pick.LOCATION_CD AS
    PICK_LOCATION_CD_DIM` -- because member names must be unique *view-wide*, so a key shared by
    several logical tables cannot keep its bare base name on all of them. Matching on `name`
    alone therefore concluded the column was undeclared and sent a perfectly ordinary
    single-column relationship down the surrogate-key path, producing a DAX calculated column
    (and a `DIRECTQUERY_CALCULATED_RELATIONSHIP_COLUMN` warning) for a join that could have used
    the real column directly.

    Only *bare* references count, via `resolve_bare_reference`: `pick.LOCATION_CD` and
    `LOCATION_CD` match, `UPPER(LOCATION_CD)` and `other_table.LOCATION_CD` do not. Joining on a
    computed expression is exactly what the surrogate path is for, so anything non-bare falls
    through to it rather than being silently treated as equivalent.

    An ambiguous match -- two declared columns over the same base column on one table -- returns
    None as well. Picking one would make the emitted join depend on member ordering, and the
    surrogate path is well-defined, so ambiguity defers to it rather than guessing.
    """
    direct = table.column(base_column)
    if direct is not None:
        return direct

    target = base_column.casefold()
    matches = [
        column
        for column in table.columns
        # A synthesised key is not a declaration; skip so a re-run cannot match its own output.
        if column.role is not ColumnRole.KEY
        and not column.name.startswith(COMPOSITE_KEY_PREFIX)
        and (
            resolved := resolve_bare_reference(
                column.expression, column.name, home_table=table.name
            )
        )
        is not None
        and resolved.casefold() == target
    ]
    return matches[0] if len(matches) == 1 else None


def _resolve_join_columns(model: Model, rel: Relationship) -> tuple[str, str] | None:
    """The declared column names both sides of `rel` should join on, or None if it needs a
    surrogate.

    None means the relationship cannot be expressed against the columns as extracted, for one
    of two reasons, both real and both common in the corpus:

    * **Composite key.** Power BI has no composite relationship, regardless of whether the
      parts are declared.
    * **A key column the semantic view does not expose.** A RELATIONSHIP may reference a base
      table column that no declared DIMENSION or FACT carries, so it never became a column of
      the Power BI table. Both relationships in the acceptance-case view are like this
      (`ORDERS` has no `ORDER_ID` member; `PEOPLE` declares no members at all), and the
      relationship would simply be unbuildable. That second case is why the projection is a
      `Value.NativeQuery` with an explicit SELECT list rather than a navigation to the whole
      table: the key can be projected from the base table even though the semantic view chose
      not to surface it.

    "Does not expose" means no declared column *carries* the base column, by name or by bare
    expression -- see `resolve_declared_column`. A merely *renamed* key is exposed, and returns
    its declared name here rather than needing a surrogate.
    """
    if rel.is_composite:
        return None
    source_table = model.table(rel.from_table)
    ref_table = model.table(rel.to_table)
    if source_table is None or ref_table is None:  # pragma: no cover - extract filters these
        return None
    source_columns = rel.source_columns or (rel.from_column,)
    ref_columns = rel.ref_columns or (rel.to_column,)
    source = resolve_declared_column(source_table, source_columns[0])
    ref = resolve_declared_column(ref_table, ref_columns[0])
    if source is None or ref is None:
        return None
    return source.name, ref.name


def synthesise_composite_keys(model: Model) -> Model:
    """Give every relationship that needs one a single hidden surrogate key on both sides.

    Without this, a relationship Power BI cannot express has to be dropped -- which silently
    disconnects a fact table from its dimension and leaves the report showing unfiltered
    totals, with nothing in the model to indicate a join went missing.
    """
    additions: dict[str, list[Column]] = defaultdict(list)
    new_relationships: list[Relationship] = []
    diagnostics: list[Diagnostic] = []

    for rel in model.relationships:
        resolved = _resolve_join_columns(model, rel)
        if resolved is not None:
            # Repoint at the declared column names. The relationship arrives carrying *base
            # table* column names, which are only also the Power BI column names when the
            # semantic view didn't rename the key -- emitting them unchanged would reference a
            # column that does not exist in the TMDL whenever it did.
            from_column, to_column = resolved
            new_relationships.append(replace(rel, from_column=from_column, to_column=to_column))
            continue

        source_columns = rel.source_columns or (rel.from_column,)
        ref_columns = rel.ref_columns or (rel.to_column,)
        source_key = _composite_key_name(source_columns)
        ref_key = _composite_key_name(ref_columns)

        source_table = model.table(rel.from_table)
        ref_table = model.table(rel.to_table)
        if source_table is None or ref_table is None:  # pragma: no cover - extract filters these
            continue

        for table, key_name, columns in (
            (source_table, source_key, source_columns),
            (ref_table, ref_key, ref_columns),
        ):
            already_present = table.column(key_name) is not None
            already_queued = any(c.name == key_name for c in additions[table.name])
            if already_present or already_queued:
                continue
            additions[table.name].append(
                Column(
                    name=key_name,
                    data_type="VARCHAR",
                    expression=_concat_expression(columns),
                    role=ColumnRole.KEY,
                    summarize_by=SummarizeBy.NONE,
                    is_hidden=True,
                    comment=(
                        "surrogate key synthesised by pbipgen for the composite relationship "
                        f"on ({', '.join(columns)})"
                    ),
                    dax_expression=translate_surrogate_key(list(columns), home_table=table.name),
                )
            )
            # The surrogate key's DAX references these columns by name in row context
            # ('table'[col]), which requires them to exist as real columns of the Power BI
            # table. Most of the time they already do (a composite key's parts are declared
            # dimensions/facts); the "undeclared join column" case in `_resolve_join_columns` is the
            # one where they do not, and the native-query SELECT used to be the only place that
            # column ever got projected. Add it here as a hidden passthrough, same guessed-type
            # convention `passes/projection.py` uses for undeclared metric references.
            for raw_name in columns:
                if table.column(raw_name) is not None:
                    continue
                if any(c.name.casefold() == raw_name.casefold() for c in additions[table.name]):
                    continue
                additions[table.name].append(
                    Column(
                        name=raw_name,
                        data_type="VARCHAR",
                        role=ColumnRole.DIMENSION,
                        summarize_by=SummarizeBy.NONE,
                        is_hidden=True,
                        comment=(
                            "projected from the base table by pbipgen: feeds the surrogate key "
                            f"{key_name}, but is not declared as a dimension or fact in the "
                            "semantic view"
                        ),
                    )
                )

        if rel.is_composite:
            message = (
                f"composite foreign key ({', '.join(source_columns)}) was reduced to a single "
                f"hidden surrogate column {source_key}, because Power BI has no composite "
                "relationships"
            )
            remedy = (
                "verify the join still matches: the SQL surrogate concatenates the parts with "
                "CHAR(31) but is discarded -- Power BI actually joins on a calculated "
                "COMBINEVALUES column keyed on a Private Use Area delimiter (DAX cannot use "
                "CHAR(31)'s ASCII counterpart: Analysis Services refuses to persist a value "
                "containing an XML-invalid character), whose per-part join predicate matches "
                "blank to blank rather than dropping the row"
            )
        else:
            message = (
                f"the join column ({', '.join(source_columns)}) is not declared as a dimension "
                f"or fact in this semantic view, so a hidden key column {source_key} is "
                "projected from the base table to carry the relationship"
            )
            remedy = (
                "declare the join column as a DIMENSION in the semantic view if report users "
                "should be able to see it"
            )

        diagnostics.append(
            Diagnostic(
                code=Code.COMPOSITE_KEY_SYNTHESISED,
                severity=Severity.WARNING,
                subject=f"{rel.from_table} -> {rel.to_table}",
                message=message,
                detail=_concat_expression(source_columns),
                remedy=remedy,
            )
        )

        new_relationships.append(replace(rel, from_column=source_key, to_column=ref_key))

    if not additions:
        return model.with_relationships(new_relationships).add_diagnostics(diagnostics)

    return (
        model.with_added_columns(additions)
        .with_relationships(new_relationships)
        .add_diagnostics(diagnostics)
    )
