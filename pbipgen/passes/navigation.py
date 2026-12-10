# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Classify each base-object table as direct-navigation-eligible or native-query-only.

Every partition today runs a `Value.NativeQuery` SELECT (`serialize/mquery.py`), which is what
triggers Power BI's native-query permission prompt on first open/refresh. That prompt exists
for *any* opaque SQL string passed to a connector, so the only way to remove it for a table is
to replace the SELECT with plain `Snowflake.Databases(...)` table navigation instead -- which
means every column on that table must resolve to either a real base column (a passthrough) or
a whitelisted DAX calculated column (`translate/column_dax.py`), because navigation cannot
express an arbitrary SQL projection.

This pass runs after `refine_relationships` (composite-key surrogates already carry
`dax_expression`, and their underlying base columns are already projected -- see
`relationships.py::synthesise_composite_keys`), after `project_undeclared_references` (so
metric-referenced base columns already exist), and after both push-down passes,
`directquery_pushdown.py::push_directquery_multiplications` and the one `build_measures` runs
(`pushdown.py`), so every pushed-down computed column already exists -- a table carrying one
must keep its native query -- and before the storage-mode legality gates
(`enforce_directquery_dax_legality` etc.), which check the DAX this pass emits.

A single unclassifiable column -- a `CASE`, an aggregate-as-dimension, an unrecognised function,
any `definition_sql`-backed table -- keeps the *whole* table on native query: one partition can
only pick one strategy, so there is no partial credit.
"""

from __future__ import annotations

from dataclasses import replace

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, ColumnRole, Model, SummarizeBy, Table
from pbipgen.translate.column_dax import resolve_bare_reference, translate_date_part

# Guessed for a base column that feeds a YEAR()/MONTH() calculated column but is not itself
# projected anywhere else -- mirrors `passes/projection.py`'s guessed-type convention. A wrong
# guess can fail a refresh or give a wrong value; see `passes/projection.py`.
_ASSUMED_DATE_TYPE = "TIMESTAMP_NTZ"


def _classify_table(table: Table) -> tuple[Table, Diagnostic | None]:
    """Return `(possibly-rewritten table, diagnostic)`. The table is unchanged if it fell back."""
    if not table.base_name or table.definition_sql:
        return table, None

    new_columns = list(table.columns)
    calculated: list[tuple[int, str]] = []  # (index into new_columns, dax)
    pending_hidden: dict[str, str] = {}  # base column name -> comment

    for index, column in enumerate(table.columns):
        if column.is_calculated:
            # Already resolved by an earlier pass (a synthesised surrogate key); that pass is
            # responsible for making sure its own base-column dependencies are projected.
            continue

        base_name = resolve_bare_reference(column.expression, column.name, home_table=table.name)
        if base_name is not None:
            continue

        translated = translate_date_part(column.sql_expression, home_table=table.name)
        if translated is None:
            return table, Diagnostic(
                code=Code.TABLE_KEPT_NATIVE_QUERY,
                severity=Severity.INFO,
                subject=table.name,
                message=(
                    f"table keeps its native-query partition because column {column.name} is "
                    "not a bare passthrough or a whitelisted expression, so direct table "
                    "navigation cannot express it"
                ),
                detail=column.sql_expression,
                remedy=(
                    "no action required unless the permission prompt must be eliminated for "
                    "this table too; only bare columns and YEAR()/MONTH() over a bare column "
                    "are currently recognised"
                ),
            )

        underlying_name, dax = translated
        calculated.append((index, dax))
        if table.column(underlying_name) is None:
            pending_hidden[underlying_name] = column.name

    measure_names = {m.name.casefold() for m in table.measures}
    for underlying_name, dimension_name in pending_hidden.items():
        if any(c.name.casefold() == underlying_name.casefold() for c in new_columns):
            continue
        if underlying_name.casefold() in measure_names:
            return table, Diagnostic(
                code=Code.TABLE_KEPT_NATIVE_QUERY,
                severity=Severity.INFO,
                subject=table.name,
                message=(
                    f"table keeps its native-query partition because base column "
                    f"{underlying_name}, which navigation would have to project for calculated "
                    f"column {dimension_name}, has the name of a measure on the table"
                ),
                remedy="rename the metric or the dimension in the semantic view",
            )
        new_columns.append(
            Column(
                name=underlying_name,
                data_type=_ASSUMED_DATE_TYPE,
                role=ColumnRole.DIMENSION,
                summarize_by=SummarizeBy.NONE,
                is_hidden=True,
                comment=(
                    "projected from the base table by pbipgen: feeds the calculated column "
                    f"{dimension_name}, but is not itself declared as a dimension or fact in "
                    "the semantic view"
                ),
            )
        )

    for index, dax in calculated:
        new_columns[index] = replace(new_columns[index], dax_expression=dax)

    return replace(table, columns=tuple(new_columns), uses_native_query=False), None


def classify_navigation(model: Model) -> Model:
    """Set `Table.uses_native_query = False` for every table direct navigation can fully express."""
    new_tables: list[Table] = []
    diagnostics: list[Diagnostic] = []

    for table in model.tables:
        rewritten, diagnostic = _classify_table(table)
        new_tables.append(rewritten)
        if diagnostic is not None:
            diagnostics.append(diagnostic)

    return model.with_tables(new_tables).add_diagnostics(diagnostics)


__all__ = ["classify_navigation"]
