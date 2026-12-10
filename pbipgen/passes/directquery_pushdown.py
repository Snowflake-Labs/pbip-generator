# Copyright 2026 Snowflake Inc.
# SPDX-License-Identifier: Apache-2.0
"""Push a DirectQuery aggregate's `*` operand into native SQL instead of DAX.

## Why this exists

`docs/known-limitations.md#multiplication-operand-order-2019`: a live Fabric DirectQuery defect
in the SQL-fold layer can silently miscompile a DAX-level multiplication depending on operand
order, confirmed absent in Import/VertiPaq mode with identical DAX. `translate/dax.py`'s
`_Translator._commutative` mitigates this for bare-column operand pairs by canonicalizing
operand order, but that is a guess: there is no principled reason a fixed ordering rule dodges
an unknown-shaped fold defect for *every* column pair, and it demonstrably does not for
`sv_sales_analysis`'s own `NET_REVENUE` (`SUM(L_EXTENDEDPRICE * (1 - L_DISCOUNT))`, one bare
operand, one compound).

The only reproduced trigger is a DAX-level `*` folded through DirectQuery. This pass removes
that trigger by construction, for the one shape it is actually confirmed to affect: a
multiplication that is the (or part of the) argument of a `SUM`/`AVERAGE`/`MIN`/`MAX` aggregate
on a DirectQuery table. The multiplication is evaluated in the native SQL sent to Snowflake
instead -- exactly the same expression the semantic view's own metric already evaluates there --
and projected as a hidden computed column, reusing the same mechanism
`passes/projection.py::project_undeclared_references` already uses for undeclared base-table
references. The metric's own SQL is rewritten to reference that column bare, so
`translate/dax.py::_render_aggregate_call` takes its bare-column branch and never emits `*` at
all.

## Scope

Only `Mul` nodes reachable inside a `SUM`/`AVERAGE`/`MIN`/`MAX` argument are rewritten -- the
same functions `_render_aggregate_call` upgrades to the X-iterator form on a non-column argument.
A multiplication used elsewhere (a non-aggregated calculated column, a ratio's `Div`) is left
alone; that shape has not been reproduced as broken. Nested products (`a * b * c`) are pushed
down as a single computed column for the whole product, not split further, because leaving the
outer `Mul` in place would still emit a DAX-level `*`.

Import-mode tables are entirely unaffected: they keep the DAX-level `SUMX(..., a * b)` shape
exactly as before, since the defect is confirmed absent there.

A multiplication is skipped only when it actually references another metric by (unqualified)
name, not merely because `ExtractedMetric.is_derived` is set -- a genuine Snowflake
`DERIVED_METRIC`'s SQL references other metrics, not base columns, so a `Mul` there is operating
on measure references and there is no base-table SQL to push it into, but `is_derived` does not
reliably signal that in general: `adapters/ossie/reader.py` sets it on *every* metric (OSSIE has
no `TABLE`-property equivalent to distinguish "plain" from "derived"), including ones that, like
a plain Snowflake metric, only reference base columns and would otherwise silently skip this
mitigation. The home table for such a metric is resolved the same way
`passes/measures.py::_infer_home_table` resolves one: from an explicit table qualifier on a
reference in its SQL, or the model's single table if there is only one.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Sequence

import sqlglot
from sqlglot import exp

from pbipgen.diagnostics import Code, Diagnostic, Severity
from pbipgen.extraction import ExtractedMetric
from pbipgen.ir import Column, ColumnRole, Model, StorageMode, SummarizeBy, Table
from pbipgen.passes.projection import ASSUMED_NUMERIC_SQL_TYPE

# The same aggregate functions `translate/dax.py::_render_aggregate_call` upgrades to an
# X-iterator on a non-column argument -- COUNT is deliberately absent, matching that module: it
# has no iterator counterpart and a product inside COUNT is not this bug's shape anyway.
_PUSHDOWN_AGGREGATES = (exp.Sum, exp.Avg, exp.Min, exp.Max)

_COLUMN_PREFIX = "_PBI_EXPR_"


def column_name_for(rendered_sql: str) -> str:
    """Deterministic, collision-safe column name for one rendered SQL expression.

    Hashed rather than built from operand names (unlike
    `passes/relationships.py::_composite_key_name`) because the expression is arbitrary SQL, not
    a short list of column names -- a name built from its text could be arbitrarily long or
    collide after truncation.
    """
    digest = hashlib.sha1(rendered_sql.encode("utf-8"), usedforsecurity=False).hexdigest()[:12]
    return f"{_COLUMN_PREFIX}{digest}"


def _top_level_muls(node: exp.Expression) -> list[exp.Mul]:
    """Maximal `Mul` subtrees under `node`.

    Stops descending the instant it finds one, so `a * b * c` (which parses as
    `Mul(Mul(a, b), c)`) yields the single outer node, not both -- pushing only the inner
    product would leave the outer `*` in DAX, which is exactly the trigger this pass exists to
    remove.
    """
    found: list[exp.Mul] = []

    def visit(n: exp.Expression) -> None:
        if isinstance(n, exp.Mul):
            found.append(n)
            return
        for value in n.args.values():
            if isinstance(value, exp.Expression):
                visit(value)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, exp.Expression):
                        visit(item)

    visit(node)
    return found


def _references_other_metric(node: exp.Expression, metric_names: set[str], own_name: str) -> bool:
    """Whether `node` names another metric via a bare (unqualified) identifier.

    A qualified reference (`table.column`) is always a base column, never a metric -- metrics
    have no table of their own to be qualified by. This is the same signal
    `passes/measures.py::_dependency_names` uses to build the derived-metric DAG.
    """
    own = own_name.casefold()
    for column in node.find_all(exp.Column):
        if not column.table and column.name.casefold() in metric_names - {own}:
            return True
    return False


def _resolve_table(
    model: Model, metric: ExtractedMetric, tree: exp.Expression, default_table: str
) -> Table | None:
    """The DirectQuery table a metric's pushed-down column would live on, or `None`.

    Mirrors `passes/measures.py::_infer_home_table`'s qualifier-based resolution for a metric
    with no `TABLE` property (every OSSIE metric): a single distinct table qualifier among the
    metric's column references names it unambiguously; with none at all, the model's own single
    table (if it has just one) is the only candidate.
    """
    if metric.table:
        return model.table(metric.table)
    table_names = {t.name.casefold(): t.name for t in model.tables}
    qualifiers = {
        table_names[column.table.casefold()]
        for column in tree.find_all(exp.Column)
        if column.table and column.table.casefold() in table_names
    }
    if len(qualifiers) == 1:
        return model.table(next(iter(qualifiers)))
    if not qualifiers and default_table:
        return model.table(default_table)
    return None


def push_directquery_multiplications(
    model: Model, metrics: Sequence[ExtractedMetric]
) -> tuple[Model, list[ExtractedMetric]]:
    """Rewrite each DirectQuery metric's `Mul`-in-aggregate arguments to a pushed-down column.

    Returns a new `Model` (with pushed-down hidden columns added) and a fresh list mirroring
    `metrics`, where an affected metric is replaced by a copy carrying the rewritten `sql`/
    `table` -- the input `metrics` sequence and its elements are never mutated (ARCH-2). The
    caller must use the returned list, not the one it passed in, so that
    `passes/measures.py::build_measures` -- which needs the rewritten SQL, not the original --
    is fed it through an explicit return value rather than a shared mutable object. Must run
    after `assign_storage_mode` (needs each table's final storage mode) and before
    `build_measures` (needs to rewrite the SQL before it is translated).
    """
    additions: dict[str, list[Column]] = defaultdict(list)
    caches: dict[str, dict[str, str]] = {}
    diagnostics: list[Diagnostic] = []
    metric_names = {m.name.casefold() for m in metrics}
    default_table = model.tables[0].name if len(model.tables) == 1 else ""

    def _cache_for(table_name: str, existing_columns: Sequence[Column]) -> dict[str, str]:
        cache = caches.get(table_name)
        if cache is None:
            cache = {c.expression: c.name for c in existing_columns if c.is_computed}
            caches[table_name] = cache
        return cache

    rewritten: list[ExtractedMetric] = []

    for metric in metrics:
        if not metric.sql or not metric.sql.strip():
            rewritten.append(metric)
            continue

        try:
            tree = sqlglot.parse_one(metric.sql, read="snowflake")
        except Exception:
            # Intentionally silent: translate/dax.py re-parses this same SQL and reports the
            # failure with its own, better-contextualised diagnostic.
            rewritten.append(metric)
            continue
        if not isinstance(tree, exp.Expression):
            rewritten.append(metric)
            continue

        table = _resolve_table(model, metric, tree, default_table)
        if table is None or table.storage_mode is not StorageMode.DIRECT_QUERY:
            rewritten.append(metric)
            continue

        cache = _cache_for(table.name, table.columns)
        changed = False

        for agg_node in list(tree.find_all(*_PUSHDOWN_AGGREGATES)):
            argument = agg_node.this
            if argument is None:
                continue
            for mul in _top_level_muls(argument):
                if _references_other_metric(mul, metric_names, metric.name):
                    # A genuine cross-metric reference (e.g. `SUM(A * b)` where `A` is another
                    # metric) has no base-table SQL to push into -- leave it for DAX.
                    continue
                rendered = mul.sql(dialect="snowflake")
                column_name = cache.get(rendered)
                if column_name is None:
                    column_name = column_name_for(rendered)
                    cache[rendered] = column_name
                    additions[table.name].append(
                        Column(
                            name=column_name,
                            data_type=ASSUMED_NUMERIC_SQL_TYPE,
                            expression=rendered,
                            role=ColumnRole.FACT,
                            summarize_by=SummarizeBy.NONE,
                            is_hidden=True,
                            comment=(
                                "computed by pbipgen: pushes a DAX-level multiplication into "
                                "native SQL to avoid a confirmed Fabric DirectQuery SQL-fold "
                                "defect -- see docs/known-limitations.md"
                                "#multiplication-operand-order-2019"
                            ),
                        )
                    )
                    diagnostics.append(
                        Diagnostic(
                            code=Code.DIRECTQUERY_MULTIPLICATION_PUSHED_DOWN,
                            severity=Severity.INFO,
                            subject=f"{table.name}.{column_name}",
                            message=(
                                f"metric {metric.name} multiplies operands inside an aggregate "
                                f"on DirectQuery table {table.name!r}; the multiplication was "
                                "pushed into a native SQL computed column instead of DAX, to "
                                "avoid a confirmed Fabric DirectQuery fold defect"
                            ),
                            detail=rendered,
                        )
                    )
                mul.replace(exp.column(column_name, quoted=True))
                changed = True

        if not changed:
            rewritten.append(metric)
            continue

        new_sql = tree.sql(dialect="snowflake")
        # The rewrite just replaced the table-qualified columns that
        # `passes/measures.py::_infer_home_table` would otherwise have used to place this metric
        # (it has no `TABLE` property of its own -- every OSSIE metric) with a bare pushed-down
        # column reference. Carry forward the table we already resolved it to, or home-table
        # inference would find no qualifier left to work from.
        new_table = metric.table or table.name
        rewritten.append(
            ExtractedMetric(
                name=metric.name,
                sql=new_sql,
                data_type=metric.data_type,
                comment=metric.comment,
                table=new_table,
                is_derived=metric.is_derived,
                access_modifier=metric.access_modifier,
                synonyms=metric.synonyms,
                format_string=metric.format_string,
                display_folder=metric.display_folder,
                fields_qualified=metric.fields_qualified,
            )
        )

    if not additions:
        return model, rewritten

    return model.with_added_columns(additions).add_diagnostics(diagnostics), rewritten


__all__ = ["column_name_for", "push_directquery_multiplications"]
