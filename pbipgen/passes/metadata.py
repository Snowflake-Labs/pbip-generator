# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Display folders, hierarchies and date tables: field-list metadata, decided from structure.

Nothing here reads meaning into a name. A measure's default folder comes from the *shape of the
DAX this generator emitted* for it; a date hierarchy comes from columns whose *SQL* is
`YEAR`/`QUARTER`/`MONTH` of a declared date column; a date table is one whose declared primary
key is a single `DATE` column. Anything else is the overlay's to say (`pbipgen.yml`).

Folders, `by-kind` policy (the default):

* **Fact sums** -- a measure `generate_fact_measures` synthesised, recognised by its exact
  `SUM('T'[C])` body under the `C_SUM` name, so a declared metric that happens to be a plain
  SUM stays at the root with the other declared metrics;
* **Time intelligence** -- an ordered window metric (`translate.dax._window`'s `VAR __curN`);
* **Statistics** -- a measure calling a statistical aggregate (median, standard deviation,
  variance, percentile);
* everything else at the root. Columns have no default folder.

An overlay `display_folders` entry beats the policy; `policy: none` turns only the policy off.

`__PBI_TimeIntelligenceEnabled = 0` is deliberately not set on the model: Fabric rejects every
annotation (`serialize/tmdl.py::render_model`), so a marked date table is the only lever.
"""

from __future__ import annotations

import re
from dataclasses import replace

import sqlglot
from sqlglot import exp

from pbipgen.config import Overlay, first_match
from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.ir import Column, Hierarchy, Measure, Model, Table
from pbipgen.passes.facts import GENERATED_MEASURE_SUFFIX
from pbipgen.translate.dax import DAX_FUNCTION_CALL, mask_literals

FACT_SUMS = "Fact sums"
TIME_INTELLIGENCE = "Time intelligence"
STATISTICS = "Statistics"

_STATISTICAL_FUNCTIONS = frozenset(
    {
        "MEDIAN",
        "MEDIANX",
        "STDEV.S",
        "STDEVX.S",
        "STDEV.P",
        "STDEVX.P",
        "VAR.S",
        "VARX.S",
        "VAR.P",
        "VARX.P",
        "PERCENTILE.INC",
        "PERCENTILEX.INC",
    }
)
_ORDERED_WINDOW = re.compile(r"\bVAR __cur\d+ = ")
# Top of the drill path first; the date column itself is always the last level.
_DATE_PARTS: tuple[tuple[type[exp.Expression], str], ...] = (
    (exp.Year, "year"),
    (exp.Quarter, "quarter"),
    (exp.Month, "month"),
)


def default_measure_folder(table: Table, measure: Measure) -> str:
    """The `by-kind` folder for `measure`, from its emitted DAX; "" for the root."""
    if measure.name.endswith(GENERATED_MEASURE_SUFFIX):
        column = measure.name[: -len(GENERATED_MEASURE_SUFFIX)]
        if measure.dax == f"SUM('{table.name.replace(chr(39), chr(39) * 2)}'[{column}])":
            return FACT_SUMS
    if _ORDERED_WINDOW.search(measure.dax):
        return TIME_INTELLIGENCE
    if _STATISTICAL_FUNCTIONS & set(DAX_FUNCTION_CALL.findall(mask_literals(measure.dax))):
        return STATISTICS
    return ""


def _folders(table: Table, overlay: Overlay | None) -> Table:
    by_kind = overlay is None or overlay.folder_policy == "by-kind"
    measure_pairs = overlay.measure_folders if overlay else ()
    column_pairs = overlay.column_folders if overlay else ()

    measures = []
    for measure in table.measures:
        folder = first_match(measure_pairs, table.name, measure.name)
        if folder is None:
            folder = (
                default_measure_folder(table, measure) if by_kind else ""
            ) or measure.display_folder
        measures.append(
            measure if folder == measure.display_folder else replace(measure, display_folder=folder)
        )
    columns = []
    for column in table.columns:
        folder = first_match(column_pairs, table.name, column.name)
        columns.append(column if folder is None else replace(column, display_folder=folder))
    return replace(table, measures=tuple(measures), columns=tuple(columns))


def _date_part(column: Column, table: Table) -> tuple[str, str] | None:
    """`(part, source column)` if `column`'s SQL is YEAR/QUARTER/MONTH of a bare column."""
    if not column.is_computed:
        return None
    try:
        tree = sqlglot.parse_one(column.sql_expression, read="snowflake")
    except Exception:
        return None
    for node_type, part in _DATE_PARTS:
        if type(tree) is node_type and isinstance(tree.this, exp.Column):
            qualifier = tree.this.table
            if qualifier and qualifier.casefold() != table.name.casefold():
                return None
            return part, tree.this.name
    return None


def _is_date(column: Column) -> bool:
    return column.data_type.strip().upper() == "DATE"


def _source_name(column: Column) -> str:
    """The base column a date dimension reads: its own name, or a bare-column expression's."""
    if column.is_computed:
        try:
            tree = sqlglot.parse_one(column.sql_expression, read="snowflake")
        except Exception:
            return column.name
        if isinstance(tree, exp.Column):
            return tree.name
    return column.name


def date_hierarchies(table: Table) -> list[Hierarchy]:
    """One `<D> Hierarchy` per visible DATE column `D` with declared date-part siblings."""
    parts: dict[str, dict[str, str]] = {}  # source column (casefold) -> part -> sibling name
    for column in table.columns:
        found = _date_part(column, table)
        if found is not None and not column.is_hidden:
            part, source = found
            parts.setdefault(source.casefold(), {}).setdefault(part, column.name)

    hierarchies = []
    taken = {
        n.casefold() for n in [c.name for c in table.columns] + [m.name for m in table.measures]
    }
    for column in table.columns:
        if not _is_date(column) or column.is_hidden:
            continue
        siblings = parts.get(column.name.casefold()) or parts.get(_source_name(column).casefold())
        if not siblings:
            continue
        name = f"{column.name} Hierarchy"
        if name.casefold() in taken:
            continue
        levels = [siblings[p] for _, p in _DATE_PARTS if p in siblings] + [column.name]
        hierarchies.append(Hierarchy(name=name, home_table=table.name, levels=tuple(levels)))
        taken.add(name.casefold())
    return hierarchies


def date_key(table: Table) -> Column | None:
    """The key column, if `table` is a date table: a single-column DATE primary key."""
    if len(table.primary_key) != 1:
        return None
    column = table.column(table.primary_key[0])
    return column if column is not None and _is_date(column) else None


def _hierarchies(table: Table, overlay: Overlay | None) -> tuple[Table, list[Diagnostic]]:
    diagnostics: list[Diagnostic] = []
    hierarchies: dict[str, Hierarchy] = {h.name.casefold(): h for h in table.hierarchies}
    for hierarchy in date_hierarchies(table):
        hierarchies.setdefault(hierarchy.name.casefold(), hierarchy)
        diagnostics.append(
            Diagnostic(
                code=Code.DATE_HIERARCHY_GENERATED,
                severity=Severity.INFO,
                subject=f"{table.name}.{hierarchy.name}",
                message="date hierarchy built from the view's own date-part columns: "
                + " > ".join(hierarchy.levels),
                remedy="rename or replace it with an overlay hierarchy of the same name",
            )
        )

    names = {
        n.casefold() for n in [c.name for c in table.columns] + [m.name for m in table.measures]
    }
    for spec in overlay.hierarchies if overlay else ():
        if spec.table.casefold() != table.name.casefold():
            continue
        levels = [table.column(level) for level in spec.levels]
        if any(level is None for level in levels):
            continue  # check_references reports it (PBIGEN121)
        if spec.name.casefold() in names:
            diagnostics.append(
                Diagnostic(
                    code=Code.HIERARCHY_NAME_COLLISION,
                    severity=Severity.ERROR,
                    subject=f"{overlay.source}:hierarchies[{spec.name!r}]"
                    if overlay
                    else spec.name,
                    message=f"hierarchy {spec.name!r} has the name of a column or measure on "
                    f"{table.name}; Power BI keeps one namespace per table",
                    remedy="give the hierarchy a different name",
                )
            )
            continue
        hierarchies[spec.name.casefold()] = Hierarchy(
            name=spec.name,
            home_table=table.name,
            levels=tuple(c.name for c in levels if c is not None),
        )
    return replace(table, hierarchies=tuple(hierarchies.values())), diagnostics


def apply_metadata(model: Model, overlay: Overlay | None = None) -> Model:
    """Set display folders and hierarchies on every table, and report each marked date table."""
    tables: list[Table] = []
    diagnostics: list[Diagnostic] = []
    for table in model.tables:
        table, found = _hierarchies(_folders(table, overlay), overlay)
        diagnostics.extend(found)
        key = date_key(table)
        if key is not None:
            table = replace(table, is_date_table=True)
            diagnostics.append(
                Diagnostic(
                    code=Code.DATE_TABLE_MARKED,
                    severity=Severity.INFO,
                    subject=f"{table.name}.{key.name}",
                    message="marked as a date table: its primary key is a single DATE column",
                    remedy="DAX time-intelligence functions also need the dates to be contiguous, "
                    "with no gaps; Power BI checks that only when a table is marked in Desktop",
                )
            )
        tables.append(table)
    return model.with_tables(tables).add_diagnostics(diagnostics)


__all__ = [
    "FACT_SUMS",
    "STATISTICS",
    "TIME_INTELLIGENCE",
    "apply_metadata",
    "date_hierarchies",
    "date_key",
    "default_measure_folder",
]
